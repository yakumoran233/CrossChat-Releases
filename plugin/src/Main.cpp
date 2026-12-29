// CrossChat - ARK: Survival Ascended 跨地图聊天插件 (AsaApi)
//
// 工作方式：
//   1. Hook 玩家公屏发言 AShooterPlayerController.ServerSendChatMessage_Implementation；
//   2. 把发言（连同角色名、EOS/SteamID、部落名、等级、角色ID、部落ID）通过本机 TCP 长连接(json 行协议)上报给跨服中转程序 crosschat-bot；
//   3. 接收中转程序下发的其它地图 / QQ 群消息，用 SendChatMessageToAll 以聊天栏形式显示给本地图全部玩家
//      （支持 <RichColor> 富文本颜色）；带 target_eos 的消息只发给指定玩家（如 /bdqq 绑定的私聊回复）。
//   4. 玩家在公屏输入绑定指令（/bdqq 123456789、bdqq123456789、绑定123456789、/bd 123456789 等）时，该消息只上报给中转程序处理，不再广播到本地图公屏。
//
// 本插件只负责“聊天”，上线/驯服/击杀等游戏日志由 crosschat-bot 直接读取服务器日志完成，
// 这样插件依赖的 AsaApi 接口最少，兼容性最好。
//
// 配置：ShooterGame/Binaries/Win64/ArkApi/Plugins/CrossChat/config.json

#include <winsock2.h>
#include <ws2tcpip.h>

#include "API/ARK/Ark.h"
#include "json.hpp"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <mutex>
#include <set>
#include <string>
#include <thread>
#include <vector>

#pragma comment(lib, "ws2_32.lib")

#ifndef PROJECT_NAME
#define PROJECT_NAME "CrossChat"
#endif

namespace CrossChat
{
	constexpr const char* kHookName = "AShooterPlayerController.ServerSendChatMessage_Implementation(FString&,EChatSendMode::Type,int)";
	constexpr const char* kTimerId = "CrossChatPump";
	constexpr const char* kPluginVersion = "1.2.2";

	struct Config
	{
		std::string map_name = "Map";
		std::string hub_host = "127.0.0.1";
		int hub_port = 10101;
		std::string token;
		int server_port = 0;
		int heartbeat_seconds = 15;
		std::vector<int> forward_modes = {0}; // EChatSendMode::GlobalChat
	};

	struct IncomingChat
	{
		std::string sender;
		std::string text;
		// 非空 = 只私聊发给这个 EOS ID 的玩家（/bdqq 绑定结果、指令回执等），为空 = 全图广播
		std::string target_eos;
	};

	Config g_cfg;

	std::atomic<bool> g_running{false};
	std::atomic<bool> g_connected{false};
	SOCKET g_sock = INVALID_SOCKET;
	std::mutex g_sock_mutex;
	std::thread g_net_thread;

	std::mutex g_in_mutex;
	std::vector<IncomingChat> g_incoming;
	std::vector<std::string> g_profile_reqs;
	std::atomic<bool> g_profile_full_sync{false};
	// 仅游戏线程访问：本趟在线且已成功上报过档案的 EOS 集合；掉线或重连中转后会自动清理/重置
	std::set<std::string> g_reported_eos;

	inline std::string ToUtf8(const FString& s)
	{
		return std::string(TCHAR_TO_UTF8(*s));
	}

	inline FString FromUtf8(const std::string& s)
	{
		return FString(AsaApi::Tools::Utf8Decode(s));
	}

	// 发到聊天框的文字会经过 FString::Format（fmt 风格），把花括号转义掉避免玩家输入 { } 时格式化失败
	inline std::string EscapeBraces(const std::string& in)
	{
		if (in.find_first_of("{}") == std::string::npos)
			return in;
		std::string out;
		out.reserve(in.size() + 8);
		for (const char c : in)
		{
			if (c == '{' || c == '}')
				out.push_back(c);
			out.push_back(c);
		}
		return out;
	}

	// 是否为绑定指令（宽松识别，需与 bot.py 的 RE_BIND_COMMAND 保持一致）：
	// 开头 / ／ ! ！ 可有可无；前缀 bdqq / bd / 绑定（不区分大小写）；中间空白与 :：=+＋ 可有可无；
	// 后面是 5~12 位 QQ 号（首位非 0）、解绑/解除/解除绑定，或留空（回用法）。其余一律当普通聊天。
	inline bool IsBdqqCommand(const std::string& raw)
	{
		const size_t b = raw.find_first_not_of(" \t\r\n");
		if (b == std::string::npos)
			return false;
		const size_t e = raw.find_last_not_of(" \t\r\n");
		std::string s = raw.substr(b, e - b + 1);
		// 去掉开头 / ／ ! ！
		while (!s.empty())
		{
			if (s[0] == '/' || s[0] == '!') { s.erase(0, 1); continue; }
			if (s.compare(0, 3, "\xEF\xBC\x8F") == 0 || s.compare(0, 3, "\xEF\xBC\x81") == 0) { s.erase(0, 3); continue; }
			break;
		}
		auto starts_ci = [&](const char* p, size_t n)
		{
			if (s.size() < n)
				return false;
			for (size_t i = 0; i < n; ++i)
			{
				const unsigned char c = static_cast<unsigned char>(s[i]);
				const unsigned char q = static_cast<unsigned char>(p[i]);
				if (std::tolower(c) != std::tolower(q))
					return false;
			}
			return true;
		};
		bool matched = false;
		if (starts_ci("bdqq", 4)) { s.erase(0, 4); matched = true; }
		else if (starts_ci("bd", 2)) { s.erase(0, 2); matched = true; }
		else if (s.compare(0, 6, "\xE7\xBB\x91\xE5\xAE\x9A") == 0) { s.erase(0, 6); matched = true; } // 绑定
		if (!matched)
			return false;
		// 中间分隔符：空白、: ： = + ＋
		while (!s.empty())
		{
			const char c = s[0];
			if (c == ' ' || c == '\t' || c == ':' || c == '=' || c == '+') { s.erase(0, 1); continue; }
			if (s.compare(0, 3, "\xEF\xBC\x9A") == 0 || s.compare(0, 3, "\xEF\xBC\x8B") == 0) { s.erase(0, 3); continue; }
			break;
		}
		if (s.empty())
			return true;
		if (s == "\xE8\xA7\xA3\xE7\xBB\x91" ||                                    // 解绑
			s == "\xE8\xA7\xA3\xE9\x99\xA4" ||                                    // 解除
			s == "\xE8\xA7\xA3\xE9\x99\xA4\xE7\xBB\x91\xE5\xAE\x9A")              // 解除绑定
			return true;
		if (s.size() >= 5 && s.size() <= 12 && s[0] >= '1' && s[0] <= '9')
		{
			for (const char c : s)
				if (c < '0' || c > '9')
					return false;
			return true;
		}
		return false;
	}

	// 输出 JSON：玩家名里偶尔有非法 UTF-8，用 replace 处理避免 dump 抛异常导致消息丢失
	inline std::string DumpJson(const nlohmann::json& j)
	{
		return j.dump(-1, ' ', false, nlohmann::json::error_handler_t::replace);
	}

	inline std::string GetPluginDir()
	{
		return AsaApi::Tools::GetCurrentDir() + "/ArkApi/Plugins/" + std::string(PROJECT_NAME) + "/";
	}

	bool LoadConfig()
	{
		const std::string path = GetPluginDir() + "config.json";
		std::ifstream file(path);
		if (!file.is_open())
		{
			Log::GetLog()->error("CrossChat: 无法打开配置文件 {}", path);
			return false;
		}

		nlohmann::json j;
		try
		{
			file >> j;
		}
		catch (const std::exception& e)
		{
			Log::GetLog()->error("CrossChat: 配置文件解析失败: {}", e.what());
			return false;
		}

		g_cfg.map_name = j.value("MapName", std::string("Map"));
		g_cfg.hub_host = j.value("HubHost", std::string("127.0.0.1"));
		g_cfg.hub_port = j.value("HubPort", 10101);
		g_cfg.token = j.value("Token", std::string(""));
		g_cfg.server_port = j.value("ServerPort", 0);
		g_cfg.heartbeat_seconds = std::max(5, j.value("HeartbeatSeconds", 15));

		g_cfg.forward_modes.clear();
		if (j.contains("ForwardModes") && j["ForwardModes"].is_array())
		{
			for (const auto& m : j["ForwardModes"])
			{
				if (m.is_number_integer())
					g_cfg.forward_modes.push_back(m.get<int>());
			}
		}
		if (g_cfg.forward_modes.empty())
			g_cfg.forward_modes.push_back(0);

		return true;
	}

	// ------------------------------------------------------------------
	//  socket helpers
	// ------------------------------------------------------------------

	bool SendAll(SOCKET s, const char* data, size_t len)
	{
		size_t sent = 0;
		while (sent < len)
		{
			const int n = send(s, data + sent, static_cast<int>(len - sent), 0);
			if (n <= 0)
				return false;
			sent += static_cast<size_t>(n);
		}
		return true;
	}

	bool SendLine(const std::string& line)
	{
		std::lock_guard<std::mutex> lock(g_sock_mutex);
		if (g_sock == INVALID_SOCKET)
			return false;

		std::string payload = line;
		payload.push_back('\n');
		if (!SendAll(g_sock, payload.data(), payload.size()))
		{
			// 只 shutdown，让读线程感知断线并负责 closesocket，避免重复关闭同一个句柄
			shutdown(g_sock, SD_BOTH);
			return false;
		}
		return true;
	}

	// 只会在网络线程里被调用
	void HandleHubLine(const std::string& line)
	{
		if (line.empty())
			return;

		nlohmann::json j = nlohmann::json::parse(line, nullptr, false);
		if (j.is_discarded() || !j.is_object())
			return;

		const std::string type = j.value("type", std::string(""));
		if (type == "chat")
		{
			IncomingChat msg;
			msg.sender = j.value("sender", std::string("Server"));
			msg.text = j.value("text", std::string(""));
			msg.target_eos = j.value("target_eos", std::string(""));
			if (msg.text.empty())
				return;
			// 去掉换行，避免污染聊天栏
			std::replace(msg.sender.begin(), msg.sender.end(), '\n', ' ');
			std::replace(msg.text.begin(), msg.text.end(), '\n', ' ');
			std::replace(msg.text.begin(), msg.text.end(), '\r', ' ');
			std::replace(msg.target_eos.begin(), msg.target_eos.end(), '\n', ' ');
			std::replace(msg.target_eos.begin(), msg.target_eos.end(), '\r', ' ');
			std::lock_guard<std::mutex> lock(g_in_mutex);
			g_incoming.push_back(std::move(msg));
		}
		else if (type == "query_profile")
		{
			// 兼容保留：按指定 EOS 查询单个角色档案，交给游戏线程 OnTimerPump 安全读取后回传
			const std::string eos_id = j.value("eos", std::string(""));
			if (eos_id.empty())
				return;
			std::lock_guard<std::mutex> lock(g_in_mutex);
			if (g_profile_reqs.size() < 200)
				g_profile_reqs.push_back(eos_id);
		}
		else if (type == "sync_profiles")
		{
			// bot 在插件连上时下发一次：通知游戏线程尽快全量同步一次在线玩家档案
			g_profile_full_sync = true;
		}
	}

	SOCKET ConnectToHub()
	{
		addrinfo hints{};
		hints.ai_family = AF_UNSPEC;
		hints.ai_socktype = SOCK_STREAM;
		hints.ai_protocol = IPPROTO_TCP;

		addrinfo* result = nullptr;
		const std::string port = std::to_string(g_cfg.hub_port);
		if (getaddrinfo(g_cfg.hub_host.c_str(), port.c_str(), &hints, &result) != 0 || !result)
			return INVALID_SOCKET;

		SOCKET s = INVALID_SOCKET;
		for (addrinfo* p = result; p; p = p->ai_next)
		{
			SOCKET candidate = socket(p->ai_family, p->ai_socktype, p->ai_protocol);
			if (candidate == INVALID_SOCKET)
				continue;
			if (connect(candidate, p->ai_addr, static_cast<int>(p->ai_addrlen)) == 0)
			{
				s = candidate;
				break;
			}
			closesocket(candidate);
		}
		freeaddrinfo(result);

		if (s != INVALID_SOCKET)
		{
			BOOL nodelay = TRUE;
			setsockopt(s, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<const char*>(&nodelay), sizeof(nodelay));
		}
		return s;
	}

	void NetThreadMain()
	{
		int backoff_ms = 1000;
		while (g_running)
		{
			SOCKET s = ConnectToHub();
			if (s == INVALID_SOCKET)
			{
				// 中转程序未启动时安静重试
				for (int waited = 0; waited < 3000 && g_running; waited += 100)
					std::this_thread::sleep_for(std::chrono::milliseconds(100));
				continue;
			}

			{
				std::lock_guard<std::mutex> lock(g_sock_mutex);
				g_sock = s;
			}
			g_connected = true;
			backoff_ms = 1000;

			{
				nlohmann::json hello;
				hello["type"] = "hello";
				hello["plugin"] = "CrossChat";
				hello["version"] = kPluginVersion;
				hello["map"] = g_cfg.map_name;
				hello["port"] = g_cfg.server_port;
				hello["token"] = g_cfg.token;
				SendLine(DumpJson(hello));
				// 连上中转后由游戏线程主动同步一次全部在线玩家档案（用于覆盖旧版存下的错误角色ID）
				g_profile_full_sync = true;
				Log::GetLog()->info("CrossChat: 已连接中转 {}:{} (地图: {})", g_cfg.hub_host, g_cfg.hub_port, g_cfg.map_name);
			}

			std::string buffer;
			char chunk[4096];
			auto last_hello = std::chrono::steady_clock::now();

			while (g_running)
			{
				fd_set readfds;
				FD_ZERO(&readfds);
				FD_SET(s, &readfds);
				timeval tv{};
				tv.tv_sec = 0;
				tv.tv_usec = 300000; // 300ms

				const int ready = select(0, &readfds, nullptr, nullptr, &tv);
				if (ready > 0 && FD_ISSET(s, &readfds))
				{
					const int n = recv(s, chunk, sizeof(chunk), 0);
					if (n <= 0)
						break;
					buffer.append(chunk, static_cast<size_t>(n));

					// 行过长保护
					if (buffer.size() > 256 * 1024)
						buffer.clear();

					size_t pos = 0;
					while ((pos = buffer.find('\n')) != std::string::npos)
					{
						std::string line = buffer.substr(0, pos);
						buffer.erase(0, pos + 1);
						if (!line.empty() && line.back() == '\r')
							line.pop_back();
						HandleHubLine(line);
					}
				}

				// 保活心跳
				const auto now = std::chrono::steady_clock::now();
				if (now - last_hello > std::chrono::seconds(g_cfg.heartbeat_seconds))
				{
					last_hello = now;
					nlohmann::json ping;
					ping["type"] = "ping";
					ping["ts"] = static_cast<long long>(std::chrono::duration_cast<std::chrono::milliseconds>(now.time_since_epoch()).count());
					SendLine(DumpJson(ping));
				}
			}

			g_connected = false;
			{
				std::lock_guard<std::mutex> lock(g_sock_mutex);
				if (g_sock == s)
					g_sock = INVALID_SOCKET;
			}
			closesocket(s);
			if (g_running)
				Log::GetLog()->warn("CrossChat: 与中转的连接断开，稍后重连");
		}
	}

	// ------------------------------------------------------------------
	//  game thread
	// ------------------------------------------------------------------

	// AsaApi 每秒在游戏线程回调一次
	// 在游戏线程采集角色档案：player_id 取角色存档 PlayerDataID（如 138282074），
	// 不再使用 PlayerState.PlayerIdField()（那是引擎内部小序号，如 289，不是角色ID）
	void FillProfileJson(AShooterPlayerController* player_controller, nlohmann::json& j)
	{
		try
		{
			if (player_controller->PlayerStateField().Get() != nullptr)
			{
				auto* state = static_cast<AShooterPlayerState*>(player_controller->PlayerStateField().Get());
				if (state != nullptr)
				{
					const int level = state->GetCharacterLevel();
					if (level > 0)
						j["level"] = level;
					FTribeData& tribe = state->MyTribeDataField();
					const std::string tribe_name = ToUtf8(tribe.TribeNameField());
					if (!tribe_name.empty())
						j["tribe"] = tribe_name;
					const int tribe_id = tribe.TribeIDField();
					if (tribe_id > 0)
						j["tribe_id"] = tribe_id;
				}
			}
			uint64_t ark_pid = 0;
			auto* shooter_char = static_cast<AShooterCharacter*>(player_controller->GetPlayerCharacter());
			if (shooter_char != nullptr && shooter_char->GetPlayerData() != nullptr)
				ark_pid = static_cast<uint64_t>(shooter_char->GetPlayerData()->MyDataField()->PlayerDataIDField());
			if (ark_pid == 0)
				ark_pid = static_cast<uint64_t>(player_controller->LinkedPlayerIDField());
			if (ark_pid != 0)
				j["player_id"] = ark_pid;
		}
		catch (const std::exception& e)
		{
			Log::GetLog()->warn("CrossChat: 读取角色档案失败: {}", e.what());
		}
	}

	// 在游戏线程为「本趟尚未上报过的在线玩家」批量推送一次档案（含真实 PlayerDataID）：
	// 连上中转/收到 sync_profiles 时全量报到一次；之后仅新上线（或掉线后重进）的玩家报到一次，不做周期性全量重发。
	void ReportUnreportedProfiles()
	{
		try
		{
			if (!g_connected)
				return;
			UWorld* world = AsaApi::GetApiUtils().GetWorld();
			if (world == nullptr)
				return;

			const bool force_all = g_profile_full_sync.exchange(false);
			if (force_all)
				g_reported_eos.clear();

			std::vector<std::pair<std::string, AShooterPlayerController*>> online_list;
			std::set<std::string> online_eos;
			for (TWeakObjectPtr<APlayerController> pc_weak : world->PlayerControllerListField())
			{
				APlayerController* pc = pc_weak.Get();
				if (pc == nullptr)
					continue;
				auto* target = static_cast<AShooterPlayerController*>(pc);
				const std::string eos_id = ToUtf8(AsaApi::IApiUtils::GetEOSIDFromController(target));
				if (eos_id.empty())
					continue;
				online_list.emplace_back(eos_id, target);
				online_eos.insert(eos_id);
			}

			// 已下线的玩家从已报到集合移除，之后重新上线时可再报到一次
			for (auto it = g_reported_eos.begin(); it != g_reported_eos.end();)
			{
				if (online_eos.find(*it) == online_eos.end())
					it = g_reported_eos.erase(it);
				else
					++it;
			}

			nlohmann::json arr = nlohmann::json::array();
			std::vector<std::string> sent_eos;
			for (const auto& entry : online_list)
			{
				if (g_reported_eos.find(entry.first) != g_reported_eos.end())
					continue;
				nlohmann::json pj;
				pj["map"] = g_cfg.map_name;
				pj["port"] = g_cfg.server_port;
				pj["player"] = ToUtf8(AsaApi::IApiUtils::GetCharacterName(entry.second));
				pj["eos"] = entry.first;
				FillProfileJson(entry.second, pj);
				arr.push_back(std::move(pj));
				sent_eos.push_back(entry.first);
				if (arr.size() >= 500)
					break;
			}
			if (!arr.empty())
			{
				nlohmann::json batch_msg;
				batch_msg["type"] = "profiles";
				batch_msg["map"] = g_cfg.map_name;
				batch_msg["port"] = g_cfg.server_port;
				batch_msg["players"] = std::move(arr);
				// 只有发送成功才记入已报到集合，失败则下一轮自动重试
				if (SendLine(DumpJson(batch_msg)))
				{
					for (const auto& e : sent_eos)
						g_reported_eos.insert(e);
				}
			}
		}
		catch (const std::exception& e)
		{
			Log::GetLog()->warn("CrossChat: 同步角色档案失败: {}", e.what());
		}
	}

	void OnTimerPump()
	{
		// 上线报到一次（必须在 batch.empty() return 之前）：无新人时仅做一次内存集合判断，不发任何网络包
		ReportUnreportedProfiles();

		// 先处理 bot 发来的单角色档案查询（必须在 batch.empty() return 之前）
		std::vector<std::string> reqs;
		{
			std::lock_guard<std::mutex> lock(g_in_mutex);
			if (!g_profile_reqs.empty())
				reqs.swap(g_profile_reqs);
		}
		for (const auto& eos_id : reqs)
		{
			try
			{
				AShooterPlayerController* target = AsaApi::GetApiUtils().FindPlayerFromEOSID(FromUtf8(eos_id));
				if (target != nullptr)
				{
					nlohmann::json pj;
					pj["type"] = "profile";
					pj["map"] = g_cfg.map_name;
					pj["port"] = g_cfg.server_port;
					pj["player"] = ToUtf8(AsaApi::IApiUtils::GetCharacterName(target));
					pj["eos"] = eos_id;
					FillProfileJson(target, pj);
					SendLine(DumpJson(pj));
				}
			}
			catch (const std::exception& e)
			{
				Log::GetLog()->warn("CrossChat: 回传角色档案失败: {}", e.what());
			}
		}

		std::vector<IncomingChat> batch;
		{
			std::lock_guard<std::mutex> lock(g_in_mutex);
			batch.swap(g_incoming);
		}
		if (batch.empty())
			return;

		for (const auto& m : batch)
		{
			try
			{
				// 花括号转义（聊天文字会经过 FString::Format）
				FString sender = FromUtf8(EscapeBraces(m.sender));
				FString text = FromUtf8(EscapeBraces(m.text));
				if (sender.IsEmpty())
					sender = L"Server";
				if (text.IsEmpty())
					continue;

				if (!m.target_eos.empty())
				{
					// 定向消息（/bdqq 绑定结果、指令回执）：只发给指定玩家
					AShooterPlayerController* target = AsaApi::GetApiUtils().FindPlayerFromEOSID(FromUtf8(m.target_eos));
					if (target != nullptr)
						AsaApi::GetApiUtils().SendChatMessage(target, sender, *text);
				}
				else
				{
					AsaApi::GetApiUtils().SendChatMessageToAll(sender, *text);
				}
			}
			catch (const std::exception& e)
			{
				Log::GetLog()->error("CrossChat: 显示跨服消息失败: {}", e.what());
			}
		}
	}

	// 把一条玩家公屏发言上报给中转程序（附带角色档案信息）
	void SendChatToHub(AShooterPlayerController* player_controller, const std::string& text, int mode)
	{
		if (!player_controller || text.empty())
			return;

		std::string player = ToUtf8(AsaApi::IApiUtils::GetCharacterName(player_controller));
		if (player.empty())
			player = "Unknown";
		const std::string eos = ToUtf8(AsaApi::IApiUtils::GetEOSIDFromController(player_controller));

		nlohmann::json j;
		j["type"] = "chat";
		j["map"] = g_cfg.map_name;
		j["port"] = g_cfg.server_port;
		j["player"] = player;
		j["eos"] = eos;
		j["text"] = text;
		j["mode"] = mode;

		// 以下档案字段尽力而为：任一取不到都不影响聊天转发
		FillProfileJson(player_controller, j);

		SendLine(DumpJson(j));
	}

	DECLARE_HOOK(AShooterPlayerController_ServerSendChatMessage_Impl, void, AShooterPlayerController*, FString*, int, int);

	void Hook_AShooterPlayerController_ServerSendChatMessage_Impl(AShooterPlayerController* player_controller, FString* message, int mode, int senderPlatform)
	{
		try
		{
			const bool can_forward = g_connected && player_controller != nullptr && message != nullptr && !message->IsEmpty();
			std::string text;
			if (can_forward)
			{
				text = ToUtf8(*message);
				// 去掉首尾空白与换行
				const auto first = text.find_first_not_of(" \t\r\n");
				if (first == std::string::npos)
				{
					text.clear();
				}
				else
				{
					const auto last = text.find_last_not_of(" \t\r\n");
					text = text.substr(first, last - first + 1);
				}
			}

			// /bdqq 绑定指令：只上报给中转程序处理（结果会私聊发回本人），不再广播到本地图公屏
			if (can_forward && !text.empty() && IsBdqqCommand(text))
			{
				SendChatToHub(player_controller, text, mode);
				return;
			}

			AShooterPlayerController_ServerSendChatMessage_Impl_original(player_controller, message, mode, senderPlatform);

			if (!can_forward || text.empty())
				return;
			if (std::find(g_cfg.forward_modes.begin(), g_cfg.forward_modes.end(), mode) == g_cfg.forward_modes.end())
				return;
			// 其它聊天指令（/xxx）不走跨服
			if (text[0] == '/')
				return;

			SendChatToHub(player_controller, text, mode);
		}
		catch (const std::exception& e)
		{
			Log::GetLog()->error("CrossChat: 转发聊天失败: {}", e.what());
		}
	}
} // namespace CrossChat

extern "C" __declspec(dllexport) void Plugin_Init()
{
	Log::Get().Init(PROJECT_NAME);
	Log::GetLog()->info("CrossChat v{} 正在加载...", CrossChat::kPluginVersion);

	CrossChat::LoadConfig();

	WSADATA wsa{};
	WSAStartup(MAKEWORD(2, 2), &wsa);

	CrossChat::g_running = true;
	CrossChat::g_net_thread = std::thread(CrossChat::NetThreadMain);

	AsaApi::GetHooks().SetHook(CrossChat::kHookName, &CrossChat::Hook_AShooterPlayerController_ServerSendChatMessage_Impl, &CrossChat::AShooterPlayerController_ServerSendChatMessage_Impl_original);
	AsaApi::GetCommands().AddOnTimerCallback(CrossChat::kTimerId, &CrossChat::OnTimerPump);

	Log::GetLog()->info("CrossChat 已加载: 地图='{}' 中转={}:{}", CrossChat::g_cfg.map_name, CrossChat::g_cfg.hub_host, CrossChat::g_cfg.hub_port);
}

extern "C" __declspec(dllexport) void Plugin_Unload()
{
	try
	{
		AsaApi::GetCommands().RemoveOnTimerCallback(CrossChat::kTimerId);
		AsaApi::GetHooks().DisableHook(CrossChat::kHookName, &CrossChat::Hook_AShooterPlayerController_ServerSendChatMessage_Impl);

		CrossChat::g_running = false;
		CrossChat::g_connected = false;
		{
			std::lock_guard<std::mutex> lock(CrossChat::g_sock_mutex);
			if (CrossChat::g_sock != INVALID_SOCKET)
				shutdown(CrossChat::g_sock, SD_BOTH);
		}
		if (CrossChat::g_net_thread.joinable())
			CrossChat::g_net_thread.join();
		WSACleanup();
		Log::GetLog()->info("CrossChat 已卸载");
	}
	catch (...)
	{
	}
}
