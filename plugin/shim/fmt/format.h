// AsaApi 的 UnrealString.h 直接 #include "fmt/format.h"，而仓库里只带了 spdlog 内置的 fmt。
// 这里做一个转发头，把它指向 spdlog/fmt/bundled/format.h，避免插件额外依赖外部 fmt。
#pragma once
#ifndef FMT_HEADER_ONLY
#define FMT_HEADER_ONLY
#endif
#ifndef FMT_USE_WINDOWS_H
#define FMT_USE_WINDOWS_H 0
#endif
#include "Logger/spdlog/fmt/bundled/format.h"
