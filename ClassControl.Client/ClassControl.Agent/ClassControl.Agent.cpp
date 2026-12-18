
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX

#include <winsock2.h>
#include <Windows.h>
#include <shlobj.h>
#pragma comment(lib, "shell32.lib")
#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "advapi32.lib")
#include <iphlpapi.h>
#include <winhttp.h>

#include <iostream>
#include <string>
#include <string_view>
#include <chrono>
#include <iomanip>
#include <ctime>
#include <mutex>
#include <atomic>
#include <filesystem>
#include <vector>
#include <sstream>
#include <algorithm>
#include <stdexcept>
#include <cstdlib>
#include <cctype>
#include <cwctype>
#include <thread>
#include <optional>
#include <regex>
#include <cstdint>
#include <iterator>
#include <functional>
#include <fstream>
#include <cstring>
#include <tlhelp32.h>
#pragma comment(lib, "advapi32.lib")

#include "json.hpp"

#pragma comment(lib, "iphlpapi.lib")
#pragma comment(lib, "winhttp.lib")

using json = nlohmann::json;
namespace fs = std::filesystem;

// ============================================================
// Application Constants
// ============================================================

constexpr std::string_view APP_NAME = "ClassControl.Agent";
constexpr std::string_view APP_VERSION = "0.1.0-dev.8";

constexpr wchar_t MUTEX_NAME[] =
L"Global\\ClassControl.Agent";

constexpr wchar_t REGISTER_PATH[] =
L"/api/v1/register";

constexpr size_t MAX_RESPONSE_SIZE = 1024 * 1024;

// ============================================================
// Global State
// ============================================================

std::atomic_bool g_running{ true };
std::mutex g_logMutex;
std::ofstream g_fileLog;
HANDLE g_stopEvent = nullptr;
HANDLE g_stateEvent = nullptr;

// ============================================================
// Logger
// ============================================================

enum class LogLevel
{
    Debug,
    Info,
    Warning,
    Error
};

const char* GetLogLevelName(LogLevel level)
{
    switch (level)
    {
    case LogLevel::Debug:
        return "DEBUG";
    case LogLevel::Info:
        return "INFO";
    case LogLevel::Warning:
        return "WARN";
    case LogLevel::Error:
        return "ERROR";
    default:
        return "UNKNOWN";
    }
}

void Log(LogLevel level, std::string_view message)
{
    std::lock_guard lock(g_logMutex);

    const auto now = std::chrono::system_clock::now();
    const auto time =
        std::chrono::system_clock::to_time_t(now);

    std::tm localTime{};
    localtime_s(&localTime, &time);

    if (g_fileLog) g_fileLog << std::put_time(&localTime, "%Y-%m-%d %H:%M:%S") << " [" << GetLogLevelName(level) << "] " << message << std::endl;
    std::cout
        << std::put_time(&localTime, "%Y-%m-%d %H:%M:%S")
        << " [" << GetLogLevelName(level) << "] "
        << message
        << std::endl;
}

// ============================================================
// String Utilities
// ============================================================

std::string ToUtf8(const std::wstring& value)
{
    if (value.empty())
        return {};

    const int size = WideCharToMultiByte(
        CP_UTF8,
        WC_ERR_INVALID_CHARS,
        value.data(),
        static_cast<int>(value.size()),
        nullptr,
        0,
        nullptr,
        nullptr
    );

    if (size <= 0)
        throw std::runtime_error("UTF-8 conversion failed");

    std::string result(size, '\0');

    if (!WideCharToMultiByte(
        CP_UTF8,
        WC_ERR_INVALID_CHARS,
        value.data(),
        static_cast<int>(value.size()),
        result.data(),
        size,
        nullptr,
        nullptr))
    {
        throw std::runtime_error("UTF-8 conversion failed");
    }

    return result;
}

std::wstring Trim(std::wstring value)
{
    const auto first = std::find_if_not(
        value.begin(),
        value.end(),
        [](wchar_t c)
        {
            return std::iswspace(c) != 0;
        }
    );

    const auto last = std::find_if_not(
        value.rbegin(),
        value.rend(),
        [](wchar_t c)
        {
            return std::iswspace(c) != 0;
        }
    ).base();

    if (first >= last)
        return {};

    return std::wstring(first, last);
}

std::runtime_error WindowsError(
    const std::string& operation)
{
    const DWORD error = GetLastError();

    return std::runtime_error(
        operation +
        " failed. Win32 error: " +
        std::to_string(error)
    );
}

// ============================================================
// Application Options
// ============================================================

bool g_serviceMode = false;


enum class RunMode
{
    None,
    Console, Service
};

struct AppOptions
{
    RunMode mode = RunMode::None;

    bool dryRun = true;
    bool explicitDryRun = false;
    bool enforce = false;
    bool showHelp = false;
    bool showVersion = false;
};

// ============================================================
// Command Line
// ============================================================

void PrintHelp()
{
    std::cout
        << APP_NAME << " " << APP_VERSION << "\n\n"
        << "Usage:\n"
        << "  ClassControl.Agent.exe --console\n"
        << "  ClassControl.Agent.exe --console --dry-run\n"
        << "  ClassControl.Agent.exe --version\n"
        << "  ClassControl.Agent.exe --help\n\n"
        << "Options:\n"
        << "  --service    Run under Windows SCM\n"
        << "  --console    Run in console mode\n"
        << "  --dry-run    Disable system modifications\n"
        << "  --enforce    Enable local enforcement (administrator)\n"
        << "  --version    Show application version\n"
        << "  --help       Show this help message\n\n"
        << "Configuration:\n"
        << "  config.ini beside the executable\n\n"
        << "Default mode is dry-run.\n";
}

bool ParseArguments(
    int argc,
    char* argv[],
    AppOptions& options)
{
    for (int i = 1; i < argc; ++i)
    {
        const std::string_view arg = argv[i];

        if (arg == "--console")
        {
            options.mode = RunMode::Console;
        }
        else if (arg == "--service")
        {
            options.mode = RunMode::Service; options.dryRun = false; options.enforce = true;
        }
        else if (arg == "--dry-run")
        {
            options.explicitDryRun = true;
            options.dryRun = true;
        }
        else if (arg == "--enforce")
        {
            options.enforce = true;
            options.dryRun = false;
        }
        else if (arg == "--help" || arg == "-h")
        {
            options.showHelp = true;
        }
        else if (arg == "--version")
        {
            options.showVersion = true;
        }
        else
        {
            Log(
                LogLevel::Error,
                std::string("Unknown argument: ") +
                std::string(arg)
            );

            return false;
        }
    }

    if (options.enforce && options.explicitDryRun) return false;
    return true;
}

// ============================================================
// Single Instance Guard
// ============================================================

class SingleInstanceGuard
{
private:
    HANDLE handle_ = nullptr;
    bool acquired_ = false;

public:
    SingleInstanceGuard()
    {
        handle_ = CreateMutexW(
            nullptr,
            FALSE,
            MUTEX_NAME
        );

        const DWORD error = GetLastError();

        if (handle_ != nullptr)
        {
            acquired_ =
                error != ERROR_ALREADY_EXISTS;
        }
    }

    ~SingleInstanceGuard()
    {
        if (handle_ != nullptr)
            CloseHandle(handle_);
    }

    SingleInstanceGuard(
        const SingleInstanceGuard&) = delete;

    SingleInstanceGuard& operator=(
        const SingleInstanceGuard&) = delete;

    bool IsAcquired() const
    {
        return acquired_;
    }
};

// ============================================================
// Console Control Handler
// ============================================================

BOOL WINAPI ConsoleControlHandler(DWORD controlType)
{
    switch (controlType)
    {
    case CTRL_C_EVENT:
    case CTRL_BREAK_EVENT:

        g_running.store(false);
        SetEvent(g_stopEvent);
        return TRUE;

    default:
        return FALSE;
    }
}

// ============================================================
// Configuration
// ============================================================

struct AppConfig
{
    std::wstring serverUrl;
    std::wstring token;

    int timeoutMs = 5000;

    std::wstring alias;
    std::wstring mac;
};

fs::path GetExecutableDirectory()
{
    std::vector<wchar_t> buffer(32768);

    const DWORD length = GetModuleFileNameW(
        nullptr,
        buffer.data(),
        static_cast<DWORD>(buffer.size())
    );

    if (length == 0 || length >= buffer.size())
    {
        throw WindowsError("GetModuleFileNameW");
    }

    return fs::path(
        std::wstring(buffer.data(), length)
    ).parent_path();
}

std::wstring ReadIni(
    const fs::path& path,
    const wchar_t* section,
    const wchar_t* key,
    const wchar_t* defaultValue = L"")
{
    wchar_t buffer[4096]{};

    const DWORD length = GetPrivateProfileStringW(
        section,
        key,
        defaultValue,
        buffer,
        static_cast<DWORD>(std::size(buffer)),
        path.c_str()
    );

    if (length >= std::size(buffer) - 1)
    {
        throw std::runtime_error(
            "Configuration value is too long"
        );
    }

    return Trim(buffer);
}



fs::path DataDirectory()
{
    PWSTR raw = nullptr;
    if (FAILED(SHGetKnownFolderPath(FOLDERID_ProgramData, 0, nullptr, &raw))) throw std::runtime_error("ProgramData unavailable");
    fs::path path(raw); CoTaskMemFree(raw); return path / L"ClassControl";
}

AppConfig LoadConfig()
{
    const fs::path configPath =
        (g_serviceMode ? DataDirectory() : GetExecutableDirectory()) / L"config.ini";


    if (!fs::exists(configPath))
    {
        throw std::runtime_error(
            "config.ini not found. "
            "Please reinstall ClassControl using Manager."
        );
    }

    if (!fs::is_regular_file(configPath))
    {
        throw std::runtime_error(
            "Invalid configuration file. "
            "Please repair or reinstall ClassControl."
        );
    }


    AppConfig config;

    config.serverUrl = ReadIni(
        configPath,
        L"Server",
        L"url"
    );

    config.token = ReadIni(
        configPath,
        L"Server",
        L"token"
    );

    config.alias = ReadIni(
        configPath,
        L"Client",
        L"alias"
    );

    config.mac = ReadIni(
        configPath,
        L"Client",
        L"mac"
    );

    const std::wstring timeout = ReadIni(
        configPath,
        L"Server",
        L"timeout_ms",
        L"5000"
    );

    try
    {
        size_t parsed = 0;

        config.timeoutMs = std::stoi(
            timeout,
            &parsed
        );

        if (parsed != timeout.size())
            throw std::invalid_argument("timeout");
    }
    catch (...)
    {
        throw std::runtime_error(
            "Invalid Server.timeout_ms"
        );
    }

    if (config.serverUrl.empty())
    {
        throw std::runtime_error(
            "Server.url is required"
        );
    }

    if (config.token.empty() ||
        config.token == L"YOUR_CLIENT_TOKEN")
    {
        throw std::runtime_error(
            "Server.token is not configured"
        );
    }

    for (const wchar_t c : config.token)
    {
        if (c < 33 || c > 126)
        {
            throw std::runtime_error(
                "Server.token contains invalid characters"
            );
        }
    }

    if (config.timeoutMs < 1000 ||
        config.timeoutMs > 60000)
    {
        throw std::runtime_error(
            "Server.timeout_ms must be 1000-60000"
        );
    }

    Log(LogLevel::Info, "Configuration loaded");

    Log(
        LogLevel::Info,
        "Configuration path: " +
        ToUtf8(configPath.wstring())
    );

    Log(
        LogLevel::Info,
        "Authentication token: Configured"
    );

    return config;
}

// ============================================================
// Client Identity
// ============================================================

std::wstring GetComputerNameString()
{
    wchar_t buffer[MAX_COMPUTERNAME_LENGTH + 1]{};

    DWORD size =
        static_cast<DWORD>(std::size(buffer));

    if (!GetComputerNameW(buffer, &size))
    {
        throw WindowsError("GetComputerNameW");
    }

    return std::wstring(buffer, size);
}

std::string FormatMacAddress(
    const BYTE* address,
    ULONG length)
{
    std::ostringstream stream;

    stream
        << std::hex
        << std::uppercase
        << std::setfill('0');

    for (ULONG i = 0; i < length; ++i)
    {
        if (i != 0)
            stream << ':';

        stream
            << std::setw(2)
            << static_cast<unsigned int>(address[i]);
    }

    return stream.str();
}

std::string NormalizeMacAddress(
    const std::string& value)
{
    std::string hex;

    for (unsigned char c : value)
    {
        if (c == ':' || c == '-')
            continue;

        if (!std::isxdigit(c))
        {
            throw std::runtime_error(
                "Invalid MAC address"
            );
        }

        hex += static_cast<char>(std::toupper(c));
    }

    if (hex.size() != 12)
    {
        throw std::runtime_error(
            "MAC address must contain 12 hex digits"
        );
    }

    if (hex == "000000000000" ||
        hex == "FFFFFFFFFFFF")
    {
        throw std::runtime_error(
            "Invalid MAC address"
        );
    }

    const unsigned int firstByte =
        std::stoul(hex.substr(0, 2), nullptr, 16);

    if ((firstByte & 1U) != 0)
    {
        throw std::runtime_error(
            "Multicast MAC address is not allowed"
        );
    }

    std::string result;

    for (size_t i = 0; i < hex.size(); i += 2)
    {
        if (i != 0)
            result += ':';

        result += hex.substr(i, 2);
    }

    return result;
}

std::string GetAutomaticMacAddress()
{
    ULONG bufferSize = 15000;

    constexpr ULONG flags =
        GAA_FLAG_SKIP_ANYCAST |
        GAA_FLAG_SKIP_MULTICAST |
        GAA_FLAG_SKIP_DNS_SERVER;

    std::vector<BYTE> buffer;

    ULONG result = ERROR_BUFFER_OVERFLOW;

    for (int attempt = 0; attempt < 3; ++attempt)
    {
        buffer.resize(bufferSize);

        result = GetAdaptersAddresses(
            AF_UNSPEC,
            flags,
            nullptr,
            reinterpret_cast<
            PIP_ADAPTER_ADDRESSES
            >(buffer.data()),
            &bufferSize
        );

        if (result != ERROR_BUFFER_OVERFLOW)
            break;
    }

    if (result != NO_ERROR)
    {
        throw std::runtime_error(
            "GetAdaptersAddresses failed: " +
            std::to_string(result)
        );
    }

    auto* adapter =
        reinterpret_cast<PIP_ADAPTER_ADDRESSES>(
            buffer.data()
            );

    struct Candidate
    {
        int priority;
        std::string mac;
        std::wstring name;
    };

    std::vector<Candidate> candidates;

    for (; adapter != nullptr;
        adapter = adapter->Next)
    {
        if (adapter->PhysicalAddressLength != 6)
            continue;

        if (adapter->OperStatus != IfOperStatusUp)
            continue;

        int priority = 0;

        if (adapter->IfType ==
            IF_TYPE_ETHERNET_CSMACD)
        {
            priority = 1;
        }
        else if (adapter->IfType ==
            IF_TYPE_IEEE80211)
        {
            priority = 2;
        }
        else
        {
            continue;
        }

        try
        {
            const std::string mac =
                NormalizeMacAddress(
                    FormatMacAddress(
                        adapter->PhysicalAddress,
                        adapter->PhysicalAddressLength
                    )
                );

            candidates.push_back({
                priority,
                mac,
                adapter->FriendlyName
                    ? adapter->FriendlyName
                    : L"Unknown"
                });
        }
        catch (const std::exception&)
        {
            continue;
        }
    }

    if (candidates.empty())
    {
        throw std::runtime_error(
            "No active Ethernet or Wi-Fi adapter found. "
            "Configure Client.mac manually."
        );
    }

    std::sort(
        candidates.begin(),
        candidates.end(),
        [](const Candidate& a, const Candidate& b)
        {
            if (a.priority != b.priority)
                return a.priority < b.priority;

            return a.mac < b.mac;
        }
    );

    const auto& selected = candidates.front();

    Log(
        LogLevel::Info,
        "Selected adapter: " +
        ToUtf8(selected.name)
    );

    return selected.mac;
}

struct ClientIdentity
{
    std::string alias;
    std::string mac;
};

ClientIdentity ResolveClientIdentity(
    const AppConfig& config)
{
    ClientIdentity identity;

    if (config.alias.empty())
    {
        identity.alias =
            ToUtf8(GetComputerNameString());

        Log(
            LogLevel::Info,
            "Client alias source: Computer name"
        );
    }
    else
    {
        identity.alias = ToUtf8(config.alias);

        Log(
            LogLevel::Info,
            "Client alias source: Configuration"
        );
    }

    if (config.mac.empty())
    {
        identity.mac = GetAutomaticMacAddress();

        Log(
            LogLevel::Info,
            "MAC address source: Automatic"
        );
    }
    else
    {
        identity.mac = NormalizeMacAddress(
            ToUtf8(config.mac)
        );

        Log(
            LogLevel::Info,
            "MAC address source: Configuration"
        );
    }

    Log(
        LogLevel::Info,
        "Client alias: " + identity.alias
    );

    Log(
        LogLevel::Info,
        "MAC address: " + identity.mac
    );

    return identity;
}

// ============================================================
// WinHTTP Handle
// ============================================================

class HttpHandle
{
private:
    HINTERNET handle_ = nullptr;

public:
    explicit HttpHandle(HINTERNET handle)
        : handle_(handle)
    {}

    ~HttpHandle()
    {
        if (handle_)
            WinHttpCloseHandle(handle_);
    }

    HttpHandle(const HttpHandle&) = delete;

    HttpHandle& operator=(
        const HttpHandle&) = delete;

    HINTERNET Get() const
    {
        return handle_;
    }

    explicit operator bool() const
    {
        return handle_ != nullptr;
    }
};

// ============================================================
// Server URL
// ============================================================

struct ServerEndpoint
{
    std::wstring host;
    INTERNET_PORT port = INTERNET_DEFAULT_HTTPS_PORT;
};

ServerEndpoint ParseServerUrl(
    const std::wstring& url)
{
    URL_COMPONENTS components{};

    components.dwStructSize = sizeof(components);

    components.dwSchemeLength = static_cast<DWORD>(-1);
    components.dwHostNameLength = static_cast<DWORD>(-1);
    components.dwUrlPathLength = static_cast<DWORD>(-1);
    components.dwExtraInfoLength = static_cast<DWORD>(-1);
    components.dwUserNameLength = static_cast<DWORD>(-1);
    components.dwPasswordLength = static_cast<DWORD>(-1);

    if (!WinHttpCrackUrl(
        url.c_str(),
        static_cast<DWORD>(url.size()),
        0,
        &components))
    {
        throw WindowsError("WinHttpCrackUrl");
    }

    if (components.nScheme != INTERNET_SCHEME_HTTPS)
    {
        throw std::runtime_error(
            "Server URL must use HTTPS"
        );
    }

    if (components.dwHostNameLength == 0)
    {
        throw std::runtime_error(
            "Server URL has no hostname"
        );
    }

    if (components.dwUserNameLength != 0 ||
        components.dwPasswordLength != 0 ||
        components.dwExtraInfoLength != 0)
    {
        throw std::runtime_error(
            "Server URL must not contain credentials, "
            "query strings or fragments"
        );
    }

    std::wstring path;

    if (components.dwUrlPathLength != 0)
    {
        path.assign(
            components.lpszUrlPath,
            components.dwUrlPathLength
        );
    }

    if (!path.empty() && path != L"/")
    {
        throw std::runtime_error(
            "Server URL must not contain a path"
        );
    }

    ServerEndpoint endpoint;

    endpoint.host.assign(
        components.lpszHostName,
        components.dwHostNameLength
    );

    endpoint.port = components.nPort;

    return endpoint;
}

// ============================================================
// HTTPS Communication
// ============================================================

struct HttpResponse
{
    DWORD statusCode = 0;
    std::string body;
};

HttpResponse HttpRequest(
    const AppConfig& config,
    const wchar_t* method,
    const wchar_t* path,
    const json* payload = nullptr)
{
    const ServerEndpoint endpoint =
        ParseServerUrl(config.serverUrl);

    HttpHandle session(
        WinHttpOpen(
            L"ClassControl.Agent/0.1",
            WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
            WINHTTP_NO_PROXY_NAME,
            WINHTTP_NO_PROXY_BYPASS,
            0
        )
    );

    if (!session)
        throw WindowsError("WinHttpOpen");

    if (!WinHttpSetTimeouts(
        session.Get(),
        config.timeoutMs,
        config.timeoutMs,
        config.timeoutMs,
        config.timeoutMs))
    {
        throw WindowsError("WinHttpSetTimeouts");
    }

    HttpHandle connection(
        WinHttpConnect(
            session.Get(),
            endpoint.host.c_str(),
            endpoint.port,
            0
        )
    );

    if (!connection)
        throw WindowsError("WinHttpConnect");

    HttpHandle request(
        WinHttpOpenRequest(
            connection.Get(),
            method,
            path,
            nullptr,
            WINHTTP_NO_REFERER,
            WINHTTP_DEFAULT_ACCEPT_TYPES,
            WINHTTP_FLAG_SECURE
        )
    );

    if (!request)
        throw WindowsError("WinHttpOpenRequest");

    // Do not forward credentials through redirects.

    DWORD redirectPolicy =
        WINHTTP_OPTION_REDIRECT_POLICY_NEVER;

    if (!WinHttpSetOption(
        request.Get(),
        WINHTTP_OPTION_REDIRECT_POLICY,
        &redirectPolicy,
        sizeof(redirectPolicy)))
    {
        throw WindowsError("Set redirect policy");
    }

    const std::wstring headers =
        L"Content-Type: application/json\r\n"
        L"Accept: application/json\r\n"
        L"Authorization: Bearer " +
        config.token +
        L"\r\n";

    const std::string body = payload ? payload->dump() : std::string{};

    if (!WinHttpSendRequest(
        request.Get(),
        headers.c_str(),
        static_cast<DWORD>(headers.size()),
        body.empty() ? nullptr : const_cast<char*>(body.data()),
        static_cast<DWORD>(body.size()),
        static_cast<DWORD>(body.size()),
        0))
    {
        throw WindowsError("WinHttpSendRequest");
    }

    if (!WinHttpReceiveResponse(
        request.Get(),
        nullptr))
    {
        throw WindowsError("WinHttpReceiveResponse");
    }

    HttpResponse response;

    DWORD statusSize =
        sizeof(response.statusCode);

    if (!WinHttpQueryHeaders(
        request.Get(),
        WINHTTP_QUERY_STATUS_CODE |
        WINHTTP_QUERY_FLAG_NUMBER,
        WINHTTP_HEADER_NAME_BY_INDEX,
        &response.statusCode,
        &statusSize,
        WINHTTP_NO_HEADER_INDEX))
    {
        throw WindowsError("WinHttpQueryHeaders");
    }

    char readBuffer[4096];

    while (true)
    {
        DWORD bytesRead = 0;

        if (!WinHttpReadData(
            request.Get(),
            readBuffer,
            sizeof(readBuffer),
            &bytesRead))
        {
            throw WindowsError("WinHttpReadData");
        }

        if (bytesRead == 0)
            break;

        if (response.body.size() + bytesRead >
            MAX_RESPONSE_SIZE)
        {
            throw std::runtime_error(
                "HTTP response exceeds size limit"
            );
        }

        response.body.append(
            readBuffer,
            bytesRead
        );
    }

    return response;
}

// ============================================================
// Client Registration
// ============================================================

struct RegistrationResult
{
    std::string clientId;

    int ttlSec = 0;
    int heartbeatIntervalSec = 0;

    std::string policyRevision;
};

RegistrationResult ParseRegistration(const HttpResponse& response,
    const ClientIdentity& identity)
{
    if (response.statusCode == 401 ||
        response.statusCode == 403)
    {
        throw std::runtime_error(
            "Server authentication failed"
        );
    }

    if (response.statusCode != 200)
    {
        throw std::runtime_error(
            "Registration rejected. HTTP " +
            std::to_string(response.statusCode)
        );
    }

    RegistrationResult result;

    try
    {
        const json data = json::parse(response.body);

        if (!data.is_object() ||
            !data.at("client_id").is_string() ||
            !data.at("ttl_sec").is_number_integer() ||
            !data.at("heartbeat_interval_sec")
            .is_number_integer() ||
            !data.at("policy_revision").is_string())
        {
            throw std::runtime_error(
                "Invalid registration response types"
            );
        }

        result.clientId =
            data.at("client_id").get<std::string>();

        const auto ttl =
            data.at("ttl_sec").get<int64_t>();

        const auto interval =
            data.at("heartbeat_interval_sec")
            .get<int64_t>();

        if (ttl <= 0 ||
            ttl > 86400 ||
            interval <= 0 ||
            interval >= ttl)
        {
            throw std::runtime_error(
                "Invalid TTL or heartbeat interval"
            );
        }

        result.ttlSec = static_cast<int>(ttl);

        result.heartbeatIntervalSec =
            static_cast<int>(interval);

        result.policyRevision =
            data.at("policy_revision")
            .get<std::string>();
    }
    catch (const json::exception&)
    {
        throw std::runtime_error(
            "Invalid registration response JSON"
        );
    }

    std::string expectedId;

    for (unsigned char c : identity.mac)
    {
        if (c != ':')
        {
            expectedId += static_cast<char>(
                std::toupper(c)
                );
        }
    }

    if (result.clientId != expectedId)
    {
        Log(
            LogLevel::Error,
            "Expected Client ID: " + expectedId
        );

        Log(
            LogLevel::Error,
            "Received Client ID: " + result.clientId
        );

        throw std::runtime_error(
            "Server returned an unexpected client ID"
        );
    }

    if (result.policyRevision.size() != 64 ||
        !std::all_of(
            result.policyRevision.begin(),
            result.policyRevision.end(),
            [](unsigned char c)
            {
                return std::isxdigit(c) != 0;
            }))
    {
        throw std::runtime_error(
            "Invalid policy revision"
        );
    }

    return result;
}

// ============================================================
// CC-C003: Policy and connection state (no system enforcement)
// ============================================================
using Mono = std::chrono::steady_clock;
using Wall = std::chrono::system_clock;
using namespace std::chrono_literals;

bool IsRevision(const std::string& value)
{
    return value.size() == 64 && value.find_first_not_of("0123456789abcdef") == std::string::npos;
}

// Server emits UTC ISO-8601 with optional six-digit fractional seconds.
Wall::time_point ParseUtc(const std::string& value)
{
    static const std::regex pattern(R"(^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,6}))?Z$)");
    std::smatch m;
    if (!std::regex_match(value, m, pattern))
        throw std::runtime_error("Invalid UTC timestamp");
    SYSTEMTIME st{};
    st.wYear = static_cast<WORD>(std::stoi(m[1]));
    st.wMonth = static_cast<WORD>(std::stoi(m[2]));
    st.wDay = static_cast<WORD>(std::stoi(m[3]));
    st.wHour = static_cast<WORD>(std::stoi(m[4]));
    st.wMinute = static_cast<WORD>(std::stoi(m[5]));
    st.wSecond = static_cast<WORD>(std::stoi(m[6]));
    if (st.wYear < 1970 || st.wYear > 9999)
        throw std::runtime_error("Timestamp outside supported range");
    FILETIME ft{};
    if (!SystemTimeToFileTime(&st, &ft))
        throw std::runtime_error("Invalid calendar date");
    ULARGE_INTEGER ticks{};
    ticks.LowPart = ft.dwLowDateTime;
    ticks.HighPart = ft.dwHighDateTime;
    // MSVC system_clock uses 100 ns ticks; use duration_cast explicitly.
    const auto seconds = (ticks.QuadPart - 116444736000000000ULL) / 10000000ULL;
    // Limit to representable system_clock range (MSVC supports these years).
    std::string fraction = m[7].str();
    fraction.resize(6, '0');
    return Wall::time_point(std::chrono::duration_cast<Wall::duration>(
        std::chrono::seconds(seconds) + std::chrono::microseconds(std::stoi(fraction))));
}

struct Policy
{
    std::string revision;
    bool enabled = false;
    Wall::time_point starts{}, expires{};
    std::vector<std::string> processes, domains;
};

Policy ParsePolicy(const std::string& body)
{
    const auto d = json::parse(body);
    Policy p;
    if (!d.is_object() || !d.at("schema_version").is_number_integer() ||
        d.at("schema_version") != 1 || !d.at("enabled").is_boolean())
        throw std::runtime_error("Unsupported policy schema");
    p.revision = d.at("revision").get<std::string>();
    if (!IsRevision(p.revision)) throw std::runtime_error("Invalid policy revision");
    p.enabled = d.at("enabled").get<bool>();
    if (p.enabled)
    {
        p.starts = ParseUtc(d.at("starts_at").get<std::string>());
        p.expires = ParseUtc(d.at("expires_at").get<std::string>());
        if (p.starts >= p.expires) throw std::runtime_error("Invalid policy interval");
    }
    else if (!d.at("starts_at").is_null() || !d.at("expires_at").is_null())
        throw std::runtime_error("Invalid disabled policy timestamps");
    static const std::regex domain(R"(^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$)");
    for (const auto* key : { "process_blocklist", "web_blocklist" })
    {
        const auto& list = d.at(key);
        if (!list.is_array() || list.size() > 500) throw std::runtime_error("Invalid policy list");
        const bool process = std::string_view(key) == "process_blocklist";
        auto& out = process ? p.processes : p.domains;
        for (const auto& item : list)
        {
            auto v = item.get<std::string>();
            if (process)
            {
                if (v.size() < 5 || v.size() > 964 || _stricmp(v.substr(v.size() - 4).c_str(), ".exe") != 0 ||
                    v.find_first_of("\\/:*?\"<>|") != std::string::npos ||
                    std::any_of(v.begin(), v.end(), [](unsigned char c) { return c < 32; }))
                    throw std::runtime_error("Invalid process name");
            }
            else if (v.size() > 253 || !std::regex_match(v, domain))
                throw std::runtime_error("Invalid domain");
            out.push_back(std::move(v));
        }
    }
    return p;
}

struct ConnectionState
{
    std::mutex mutex;
    bool registered = false;
    Mono::time_point deadline{};
    std::string serverRevision;
    std::optional<Policy> policy;
    std::string appliedRevision;
};

void Invalidate(ConnectionState& state)
{
    std::lock_guard lock(state.mutex);
    state.registered = false;
    state.policy.reset();
    state.appliedRevision.clear();
    SetEvent(g_stateEvent);
}

void NetworkLoop(const AppConfig& config, const ClientIdentity& identity, ConnectionState& state)
{
    RegistrationResult session;
    bool registered = false;
    auto next = Mono::now();
    while (g_running.load())
    {
        const auto delay = std::chrono::ceil<std::chrono::milliseconds>(next - Mono::now()).count();
        if (WaitForSingleObject(g_stopEvent, static_cast<DWORD>(std::clamp<int64_t>(delay, 0, 86400000))) != WAIT_TIMEOUT) break;
        bool leaseAccepted = false;
        try
        {
            json revision = nullptr;
            {
                std::lock_guard lock(state.mutex);
                if (!state.registered || Mono::now() >= state.deadline)
                    registered = false;
                if (registered && state.policy && state.appliedRevision == state.serverRevision)
                    revision = state.appliedRevision;
            }
            const bool wasRegistered = registered;
            const auto sent = Mono::now();
            const json payload = registered ? json{ { "client_id", session.clientId },{ "policy_revision", revision } } :
                json{ { "alias", identity.alias },{ "mac", identity.mac } };
            const auto response = HttpRequest(config, L"POST", registered ? L"/api/v1/heartbeat" : REGISTER_PATH, &payload);
            if (response.statusCode == 401 || response.statusCode == 403 || (registered && response.statusCode == 404))
            {
                Invalidate(state);
                registered = false;
                Log(LogLevel::Warning, "Session rejected: HTTP " + std::to_string(response.statusCode));
                next = Mono::now() + (response.statusCode == 404 ? 0s : 15s);
                continue;
            }
            session = ParseRegistration(response, identity);
            if (!IsRevision(session.policyRevision)) throw std::runtime_error("Invalid server revision");
            const auto deadline = sent + std::chrono::seconds(session.ttlSec);
            if (Mono::now() >= deadline) throw std::runtime_error("Registration response arrived after TTL");
            bool fetch = false;
            {
                std::lock_guard lock(state.mutex);
                if (!wasRegistered || !state.registered || Mono::now() >= state.deadline || state.serverRevision != session.policyRevision)
                {
                    state.policy.reset();
                    state.appliedRevision.clear();
                }
                state.registered = true;
                state.deadline = deadline;
                state.serverRevision = session.policyRevision;
                fetch = !state.policy;
                SetEvent(g_stateEvent);
            }
            registered = true;
            leaseAccepted = true;
            next = sent + std::chrono::seconds(session.heartbeatIntervalSec);
            Log(LogLevel::Info, std::string(wasRegistered ? "Heartbeat OK" : "Client registration successful") +
                " | ID=" + session.clientId + " | TTL=" + std::to_string(session.ttlSec) +
                " | interval=" + std::to_string(session.heartbeatIntervalSec) + " | revision=" + session.policyRevision);
            if (fetch && g_running.load())
            {
                const auto responsePolicy = HttpRequest(config, L"GET", L"/policy.json");
                if (responsePolicy.statusCode == 401 || responsePolicy.statusCode == 403)
                {
                    Invalidate(state);
                    registered = false;
                    next = Mono::now() + 15s;
                    continue;
                }
                if (responsePolicy.statusCode != 200) throw std::runtime_error("Policy HTTP " + std::to_string(responsePolicy.statusCode));
                auto policy = ParsePolicy(responsePolicy.body);
                if (policy.revision != session.policyRevision) throw std::runtime_error("Policy changed during download; retry on heartbeat");
                {
                    std::lock_guard lock(state.mutex);
                    if (state.registered && Mono::now() < state.deadline && g_running.load())
                    {
                        Log(LogLevel::Info, "Policy loaded | revision=" + policy.revision + " | processes=" +
                            std::to_string(policy.processes.size()) + " | domains=" + std::to_string(policy.domains.size()));
                        state.policy = std::move(policy);
                        SetEvent(g_stateEvent);
                    }
                }
            }
        }
        catch (const std::exception&)
        {
            // Do not print arbitrary JSON exception text (may contain response data).
            Log(LogLevel::Warning, leaseAccepted ? "Policy download/validation failed; retry scheduled" : "Registration/heartbeat failed; retry scheduled");
            if (!leaseAccepted) next = Mono::now() + 5s;
        }
    }
}

// CC-C004: local enforcement. Console development only.
std::wstring FromUtf8(const std::string& s)
{
    if (s.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s.data(), static_cast<int>(s.size()), nullptr, 0);
    if (!n) throw WindowsError("MultiByteToWideChar");
    std::wstring out(n, L'\0');
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s.data(), static_cast<int>(s.size()), out.data(), n))
        throw WindowsError("MultiByteToWideChar");
    return out;
}

std::string ReadBytes(const fs::path& path)
{
    std::ifstream in(path, std::ios::binary);
    if (!in) throw std::runtime_error("Cannot read local state file");
    std::string data((std::istreambuf_iterator<char>(in)), {});
    if (in.bad() || data.size() > 4 * 1024 * 1024) throw std::runtime_error("Invalid local state file");
    return data;
}

void AtomicWrite(const fs::path& path, const std::string& data, bool replace)
{
    auto temp = path;
    temp += L".classcontrol.tmp";
    HANDLE h = CreateFileW(temp.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) throw WindowsError("Create temporary file");
    DWORD written = 0;
    bool ok = WriteFile(h, data.data(), static_cast<DWORD>(data.size()), &written, nullptr) && written == data.size() && FlushFileBuffers(h);
    CloseHandle(h);
    if (ok) ok = replace ? !!ReplaceFileW(path.c_str(), temp.c_str(), nullptr, 0, nullptr, nullptr) :
        !!MoveFileExW(temp.c_str(), path.c_str(), MOVEFILE_WRITE_THROUGH);
    if (!ok) { DeleteFileW(temp.c_str()); throw std::runtime_error("Atomic file update failed"); }
}

fs::path HostsPath()
{
    wchar_t dir[MAX_PATH]{};
    UINT n = GetSystemDirectoryW(dir, MAX_PATH);
    if (!n || n >= MAX_PATH) throw WindowsError("GetSystemDirectoryW");
    return fs::path(dir) / L"drivers" / L"etc" / L"hosts";
}

// Own complete marker lines only. Refuse malformed/duplicate markers.
std::string StripHostsBlock(const std::string& input)
{
    if (input.find('\0') != std::string::npos) throw std::runtime_error("Unsupported hosts encoding");
    std::string out;
    bool inside = false, seen = false;
    for (size_t pos = 0; pos < input.size(); )
    {
        auto end = input.find('\n', pos);
        if (end == std::string::npos) end = input.size(); else ++end;
        auto raw = input.substr(pos, end - pos), line = raw;
        while (!line.empty() && (line.back() == '\r' || line.back() == '\n')) line.pop_back();
        if (line == "# BEGIN CLASSCONTROL") { if (inside || seen) throw std::runtime_error("Duplicate hosts marker"); inside = seen = true; }
        else if (line == "# END CLASSCONTROL") { if (!inside) throw std::runtime_error("Unmatched hosts marker"); inside = false; }
        else if (!inside) out += raw;
        pos = end;
    }
    if (inside) throw std::runtime_error("Incomplete hosts marker");
    return out;
}

void SetHosts(const std::vector<std::string>& domains)
{
    auto path = HostsPath();
    auto old = ReadBytes(path), next = StripHostsBlock(old);
    if (!domains.empty())
    {
        if (!next.empty() && next.back() != '\n') next += "\r\n";
        next += "# BEGIN CLASSCONTROL\r\n";
        for (const auto& d : domains) next += "127.0.0.1 " + d + "\r\n::1 " + d + "\r\n";
        next += "# END CLASSCONTROL\r\n";
    }
    if (old == next) return;
    if (ReadBytes(path) != old) throw std::runtime_error("Hosts changed concurrently");
    AtomicWrite(path, next, true);
    HMODULE dns = LoadLibraryW(L"dnsapi.dll");
    using Flush = BOOL(WINAPI*)();
    auto flush = dns ? reinterpret_cast<Flush>(GetProcAddress(dns, "DnsFlushResolverCache")) : nullptr;
    if (!flush || !flush()) Log(LogLevel::Warning, "DNS cache flush failed");
    if (dns) FreeLibrary(dns);
    Log(LogLevel::Info, "Hosts updated | domains=" + std::to_string(domains.size()));
}

struct RegistryValue { DWORD type = 0; std::vector<BYTE> bytes; bool exists = false; };
const wchar_t* BrowserKeys[] = { L"SOFTWARE\\Policies\\Google\\Chrome", L"SOFTWARE\\Policies\\Microsoft\\Edge" };
const wchar_t* BrowserNames[] = { L"BuiltInDnsClientEnabled", L"DnsOverHttpsMode" };
RegistryValue ReadRegistry(int k, int v)
{
    RegistryValue result;
    HKEY key{};
    auto rc = RegOpenKeyExW(HKEY_LOCAL_MACHINE, BrowserKeys[k], 0, KEY_QUERY_VALUE | KEY_WOW64_64KEY, &key);
    if (rc == ERROR_FILE_NOT_FOUND) return result;
    if (rc != ERROR_SUCCESS) throw std::runtime_error("Cannot open browser policy");
    DWORD size = 0;
    rc = RegQueryValueExW(key, BrowserNames[v], nullptr, &result.type, nullptr, &size);
    if (rc == ERROR_SUCCESS && size <= 65536) {
        result.bytes.resize(size);
        rc = RegQueryValueExW(key, BrowserNames[v], nullptr, &result.type, result.bytes.data(), &size);
        result.exists = rc == ERROR_SUCCESS;
    }
    else if (rc == ERROR_SUCCESS) rc = ERROR_INVALID_DATA;
    RegCloseKey(key);
    if (rc != ERROR_SUCCESS && rc != ERROR_FILE_NOT_FOUND) throw std::runtime_error("Cannot read browser policy");
    return result;
}
RegistryValue DesiredRegistry(int v)
{
    RegistryValue r; r.exists = true;
    if (v == 0) { r.type = REG_DWORD; r.bytes = { 0,0,0,0 }; }
    else { r.type = REG_SZ; const wchar_t text[] = L"off"; const auto* p = reinterpret_cast<const BYTE*>(text); r.bytes.assign(p, p + sizeof(text)); }
    return r;
}
bool SameRegistry(const RegistryValue& a, const RegistryValue& b)
{
    return a.exists == b.exists && (!a.exists || (a.type == b.type && a.bytes == b.bytes));
}
void WriteRegistry(int k, int v, const RegistryValue& r)
{
    HKEY key{};
    auto rc = RegCreateKeyExW(HKEY_LOCAL_MACHINE, BrowserKeys[k], 0, nullptr, 0, KEY_SET_VALUE | KEY_WOW64_64KEY, nullptr, &key, nullptr);
    if (rc != ERROR_SUCCESS) throw std::runtime_error("Cannot open writable browser policy");
    rc = r.exists ? RegSetValueExW(key, BrowserNames[v], 0, r.type, r.bytes.data(), static_cast<DWORD>(r.bytes.size())) : RegDeleteValueW(key, BrowserNames[v]);
    RegCloseKey(key);
    if (rc != ERROR_SUCCESS && !(rc == ERROR_FILE_NOT_FOUND && !r.exists)) throw std::runtime_error("Cannot update browser policy");
}

class BrowserPolicies
{
public:
    void Apply()
    {
        for (int k = 0; k < 2; ++k) for (int v = 0; v < 2; ++v)
            if (!SameRegistry(ReadRegistry(k, v), DesiredRegistry(v))) WriteRegistry(k, v, DesiredRegistry(v));
        Log(LogLevel::Info, "Browser DNS policies verified; restart browsers if changed");
    }
};

void CheckElevation()
{
    HANDLE token{};
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) throw WindowsError("OpenProcessToken");
    TOKEN_ELEVATION elevation{}; DWORD size{};
    bool ok = GetTokenInformation(token, TokenElevation, &elevation, sizeof(elevation), &size);
    CloseHandle(token);
    if (!ok || !elevation.TokenIsElevated) throw std::runtime_error("Enforcement requires administrator elevation");
}

bool EnforceProcesses(const std::vector<std::string>& names)
{
    if (names.empty()) return true;
    bool success = true;
    std::vector<std::wstring> targets;
    for (const auto& n : names) targets.push_back(FromUtf8(n));
    const wchar_t* protectedNames[] = { L"ClassControl.Agent.exe",L"ClassControl.Manager.exe",L"explorer.exe",L"winlogon.exe",L"csrss.exe",L"lsass.exe",L"services.exe",L"svchost.exe",L"smss.exe",L"wininit.exe",L"dwm.exe",L"taskmgr.exe",L"powershell.exe",L"pwsh.exe",L"cmd.exe",L"conhost.exe",L"WindowsTerminal.exe",L"MsMpEng.exe" };
    DWORD ownSession{};
    if (!ProcessIdToSessionId(GetCurrentProcessId(), &ownSession) || (!g_serviceMode && ownSession == 0)) return false;
    HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snapshot == INVALID_HANDLE_VALUE) throw WindowsError("Process snapshot");
    PROCESSENTRY32W e{}; e.dwSize = sizeof(e);
    if (Process32FirstW(snapshot, &e)) do {
        if (!g_running.load()) break;
        if (e.th32ProcessID == GetCurrentProcessId()) continue;
        if (std::any_of(std::begin(protectedNames), std::end(protectedNames), [&](auto n) {return _wcsicmp(n, e.szExeFile) == 0; })) continue;
        if (!std::any_of(targets.begin(), targets.end(), [&](const auto& n) {return _wcsicmp(n.c_str(), e.szExeFile) == 0; })) continue;
        DWORD session{};
        if (!ProcessIdToSessionId(e.th32ProcessID, &session) || (g_serviceMode ? session == 0 : session != ownSession)) continue;
        HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE, FALSE, e.th32ProcessID);
        if (!process) { Log(LogLevel::Warning, "Cannot open blocked process"); success = false; continue; }
        wchar_t path[32768]; DWORD len = static_cast<DWORD>(std::size(path));
        // Recheck executable name on the opened handle to reduce PID reuse risk.
        if (QueryFullProcessImageNameW(process, 0, path, &len) && _wcsicmp(fs::path(std::wstring(path, len)).filename().c_str(), e.szExeFile) == 0) {
            BOOL critical = FALSE;
            if (IsProcessCritical(process, &critical) && !critical && TerminateProcess(process, 1)) Log(LogLevel::Info, "Blocked process terminated: " + ToUtf8(e.szExeFile));
            else success = false;
        }
        else success = false;
        CloseHandle(process);
    } while (Process32NextW(snapshot, &e));
    CloseHandle(snapshot);
    return success;
}

int RunAgent(const AppOptions& options)
{
    Log(LogLevel::Info, std::string(APP_NAME) + " " + std::string(APP_VERSION));
    Log(LogLevel::Info, options.dryRun ? "Run mode: Console | Dry-run" : "Run mode: Enforcement enabled");
    BrowserPolicies browser;
    if (!options.dryRun) { CheckElevation(); SetHosts({}); }
    if (!g_running.load()) return EXIT_SUCCESS;
    const auto config = LoadConfig();
    const auto endpoint = ParseServerUrl(config.serverUrl);
    Log(LogLevel::Info, "Server: https://" + ToUtf8(endpoint.host) + ":" + std::to_string(endpoint.port));
    const auto identity = ResolveClientIdentity(config);
    if (!options.dryRun) browser.Apply();
    ConnectionState state;
    if (!g_running.load()) return EXIT_SUCCESS;
    std::thread network(NetworkLoop, std::cref(config), std::cref(identity), std::ref(state));
    std::string previous;
    std::vector<std::string> currentDomains;

    int result = EXIT_SUCCESS;
    const HANDLE events[] = { g_stopEvent, g_stateEvent };
    try {
        while (g_running.load()) {
            auto wait = 1000ms;
            std::string mode, revision;
            std::vector<std::string> domains, processes;
            {
                std::lock_guard lock(state.mutex);
                const auto now = Mono::now();
                const auto wall = Wall::now();
                if (state.registered && now >= state.deadline) {
                    state.registered = false; state.policy.reset(); state.appliedRevision.clear();
                    Log(LogLevel::Warning, "TTL expired; fail-open");
                }
                if (!state.registered) mode = "FAIL-OPEN: no valid lease";
                else if (!state.policy) mode = "FAIL-OPEN: policy unavailable";
                else {
                    revision = state.policy->revision;
                    if (!state.policy->enabled) mode = "DISABLED: server policy disabled";
                    else if (wall < state.policy->starts) {
                        mode = "WAITING: policy not started";
                        wait = std::min(wait, std::chrono::ceil<std::chrono::milliseconds>(state.policy->starts - wall));
                    }
                    else if (wall >= state.policy->expires) mode = "FAIL-OPEN: policy expired";
                    else {
                        mode = options.dryRun ? "ACTIVE (dry-run): " : "ACTIVE (enforce): ";
                        mode += revision; domains = state.policy->domains; processes = state.policy->processes;
                        wait = std::min(wait, std::chrono::ceil<std::chrono::milliseconds>(state.policy->expires - wall));
                    }
                }
                if (state.registered) wait = std::min(wait, std::chrono::ceil<std::chrono::milliseconds>(state.deadline - now));
            }
            {
                std::lock_guard lock(state.mutex);
                if (!g_running.load() || !state.registered || !state.policy || state.policy->revision != revision || Mono::now() >= state.deadline || (state.policy->enabled && Wall::now() >= state.policy->expires)) {
                    domains.clear(); processes.clear(); revision.clear();
                }
            }
            bool applied = true;
            if (!options.dryRun) {
                const auto serverHost = ToUtf8(endpoint.host);
                if (std::any_of(domains.begin(), domains.end(), [&](const auto& d) { return _stricmp(d.c_str(), serverHost.c_str()) == 0; }))
                    throw std::runtime_error("Policy must not block the control server");

                if (domains != currentDomains) { SetHosts(domains); currentDomains = domains; }
                // Keep DNS settings stable until agent shutdown, so browser restart is not required per revision.
                applied = EnforceProcesses(processes);
            }
            {
                std::lock_guard lock(state.mutex);
                if (state.registered && state.policy && state.policy->revision == revision && Mono::now() < state.deadline)
                    state.appliedRevision = applied ? revision : std::string{};
            }
            if (mode != previous) { Log(LogLevel::Info, mode); previous = mode; }
            auto r = WaitForMultipleObjects(2, events, FALSE, static_cast<DWORD>(std::max<int64_t>(0, wait.count())));
            if (r == WAIT_OBJECT_0) break;
            if (r == WAIT_FAILED) throw WindowsError("WaitForMultipleObjects");
        }
    }
    catch (const std::exception& e) {
        Log(LogLevel::Error, e.what()); result = EXIT_FAILURE;
    }
    catch (...) { result = EXIT_FAILURE; }
    g_running.store(false); SetEvent(g_stopEvent);
    Log(LogLevel::Info, "Shutdown requested; fail-open");
    if (!options.dryRun) {
        try { SetHosts({}); }
        catch (...) { Log(LogLevel::Error, "Hosts cleanup failed; restart elevated for recovery"); result = EXIT_FAILURE; }

    }
    network.join();
    Log(LogLevel::Info, "Agent stopped");
    return result;
}

// ============================================================
// Entry Point
// ============================================================

SERVICE_STATUS_HANDLE g_scm = nullptr;
SERVICE_STATUS g_status{};
std::mutex g_serviceMutex;
void ReportService(DWORD state, DWORD error = 0)
{
    std::lock_guard lock(g_serviceMutex);
    g_status.dwServiceType = SERVICE_WIN32_OWN_PROCESS;
    g_status.dwCurrentState = state;
    g_status.dwControlsAccepted = state == SERVICE_RUNNING ? SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN : 0;
    g_status.dwWin32ExitCode = error;
    g_status.dwWaitHint = state == SERVICE_STOP_PENDING ? 120000 : state == SERVICE_START_PENDING ? 10000 : 0;
    g_status.dwCheckPoint = g_status.dwWaitHint ? 1 : 0;
    SetServiceStatus(g_scm, &g_status);
}
DWORD WINAPI ServiceControl(DWORD control, DWORD, LPVOID, LPVOID)
{
    if (control == SERVICE_CONTROL_STOP || control == SERVICE_CONTROL_SHUTDOWN) {
        ReportService(SERVICE_STOP_PENDING); g_running.store(false); SetEvent(g_stopEvent);
    }
    return NO_ERROR;
}
void WINAPI ServiceMain(DWORD, LPWSTR*)
{
    g_serviceMode = true;
    g_scm = RegisterServiceCtrlHandlerExW(L"ClassControlAgent", ServiceControl, nullptr);
    if (!g_scm) return;
    ReportService(SERVICE_START_PENDING);
    SingleInstanceGuard guard;
    g_stopEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    g_stateEvent = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    int result = EXIT_FAILURE;
    if (guard.IsAcquired() && g_stopEvent && g_stateEvent) {
        try {
            g_fileLog.open(DataDirectory() / L"logs" / L"agent.log", std::ios::app);
            if (!g_fileLog) throw std::runtime_error("Cannot open agent log");
            AppOptions options; options.mode = RunMode::Service; options.dryRun = false; options.enforce = true;
            ReportService(SERVICE_RUNNING);
            result = RunAgent(options);
        }
        catch (const std::exception& e) { Log(LogLevel::Error, e.what()); }
        catch (...) { Log(LogLevel::Error, "Unknown service error"); }
    }
    ReportService(SERVICE_STOPPED, result == EXIT_SUCCESS ? NO_ERROR : ERROR_GEN_FAILURE);
    if (g_stopEvent) CloseHandle(g_stopEvent);
    if (g_stateEvent) CloseHandle(g_stateEvent);
}

int main(int argc, char* argv[])
{
    SetConsoleOutputCP(CP_UTF8);

    AppOptions options;

    if (!ParseArguments(argc, argv, options))
    {
        PrintHelp();
        return EXIT_FAILURE;
    }

    if (options.showVersion)
    {
        std::cout
            << APP_NAME << " "
            << APP_VERSION << std::endl;

        return EXIT_SUCCESS;
    }

    if (options.showHelp ||
        options.mode == RunMode::None)
    {
        PrintHelp();
        return EXIT_SUCCESS;
    }

    if (options.mode == RunMode::Service) {
        SERVICE_TABLE_ENTRYW table[] = { { const_cast<LPWSTR>(L"ClassControlAgent"), ServiceMain },{ nullptr, nullptr } };
        return StartServiceCtrlDispatcherW(table) ? EXIT_SUCCESS : EXIT_FAILURE;
    }

    SingleInstanceGuard instanceGuard;

    if (!instanceGuard.IsAcquired())
    {
        Log(
            LogLevel::Error,
            "Another instance is running "
            "or mutex creation failed."
        );

        return EXIT_FAILURE;
    }

    g_stopEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    g_stateEvent = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    if (!g_stopEvent || !g_stateEvent)
    {
        if (g_stopEvent) CloseHandle(g_stopEvent);
        if (g_stateEvent) CloseHandle(g_stateEvent);
        return EXIT_FAILURE;
    }

    if (!SetConsoleCtrlHandler(
        ConsoleControlHandler,
        TRUE))
    {
        Log(
            LogLevel::Error,
            "Failed to register console control handler."
        );
        CloseHandle(g_stopEvent);
        CloseHandle(g_stateEvent);
        return EXIT_FAILURE;
    }

    int result = EXIT_FAILURE;

    try
    {
        result = RunAgent(options);
    }
    catch (const std::exception& exception)
    {
        Log(
            LogLevel::Error,
            exception.what()
        );

        Log(
            LogLevel::Info,
            "Agent startup failed; check recovery status before deployment"
        );
    }
    catch (...)
    {
        Log(
            LogLevel::Error,
            "Unknown application error"
        );
    }

    SetConsoleCtrlHandler(
        ConsoleControlHandler,
        FALSE
    );

    CloseHandle(g_stopEvent);
    CloseHandle(g_stateEvent);

    return result;
}
