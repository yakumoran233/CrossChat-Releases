cmake_minimum_required(VERSION 3.20)
project(CrossChat LANGUAGES CXX)

# ---------------------------------------------------------------------------
#  CrossChat.dll — ASA / AsaApi 跨服聊天插件
#
#  依赖目录结构（与 ASA-Plugin-Template 一致）：
#    extern/AsaApi/                     ← git clone https://github.com/ArkServerApi/AsaApi
#    extern/AsaApi/out_lib/AsaApi.lib   ← 官方发布包 Lib/AsaApi.lib（或自行编译 AsaApi 得到）
#
#  构建（x64 Native Tools Command Prompt / VS 开发者命令行）：
#    cmake -S . -B build -A x64
#    cmake --build build --config Release
# ---------------------------------------------------------------------------

if(NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
    message(FATAL_ERROR "CrossChat 必须编译为 x64")
endif()

set(ASAAPI_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/extern/AsaApi")
set(ASAAPI_PUBLIC "${ASAAPI_ROOT}/AsaApi/Core/Public")
set(ASAAPI_LIB "${ASAAPI_ROOT}/out_lib/AsaApi.lib")

if(NOT EXISTS "${ASAAPI_PUBLIC}/API/ARK/Ark.h")
    message(FATAL_ERROR "未找到 AsaApi 头文件: ${ASAAPI_PUBLIC}/API/ARK/Ark.h\n请先把 AsaApi 仓库放到 extern/AsaApi/")
endif()
if(NOT EXISTS "${ASAAPI_LIB}")
    message(FATAL_ERROR "未找到 ${ASAAPI_LIB}\n请从 AsaApi 发布包中复制 Lib/AsaApi.lib 到 extern/AsaApi/out_lib/")
endif()

add_library(CrossChat SHARED src/Main.cpp)

target_include_directories(CrossChat PRIVATE
    "${ASAAPI_PUBLIC}"
    "${ASAAPI_PUBLIC}/API/UE"
    "${CMAKE_CURRENT_SOURCE_DIR}/shim"
)

target_compile_definitions(CrossChat PRIVATE
    PROJECT_NAME="CrossChat"
    NDEBUG
    _WINDOWS
    _USRDLL
    UNICODE
    _UNICODE
    NOMINMAX
    WIN32_LEAN_AND_MEAN
)

target_compile_options(CrossChat PRIVATE /utf-8 /EHsc /MD /W3 /permissive- /std:c++20)

target_link_libraries(CrossChat PRIVATE
    "${ASAAPI_LIB}"
    ws2_32
)

set_target_properties(CrossChat PROPERTIES
    OUTPUT_NAME "CrossChat"
    PREFIX ""
    SUFFIX ".dll"
)

# Release 输出放到 dist/
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/dist")
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY_RELEASE "${CMAKE_CURRENT_SOURCE_DIR}/dist")
