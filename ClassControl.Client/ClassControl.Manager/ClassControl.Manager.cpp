#ifndef UNICODE
#define UNICODE
#endif

#ifndef _UNICODE
#define _UNICODE
#endif

#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <shlobj.h>
#include <sddl.h>
#include <filesystem>
#include <stdexcept>
#include <string>
#include <fstream>
#include <vector>
#pragma comment(lib,"advapi32.lib")
#pragma comment(lib,"shell32.lib")
#pragma comment(lib,"ole32.lib")
namespace fs = std::filesystem;
constexpr wchar_t ServiceName[] = L"ClassControlAgent";
HWND statusBox;
void Check(bool ok, const char* message) { if (!ok) throw std::runtime_error(message); }
struct Sc { SC_HANDLE h; ~Sc() { if (h) CloseServiceHandle(h); } };
fs::path Folder(REFKNOWNFOLDERID id) { PWSTR p = nullptr; Check(SUCCEEDED(SHGetKnownFolderPath(id, 0, nullptr, &p)), "Known folder unavailable"); fs::path r(p); CoTaskMemFree(p); return r / L"ClassControl"; }
fs::path Source() { wchar_t p[32768]; DWORD n = GetModuleFileNameW(nullptr, p, 32768); Check(n && n < 32768, "Executable path unavailable"); return fs::path(std::wstring(p, n)).parent_path(); }
void SecureDirectory(const fs::path& p) {
    PSECURITY_DESCRIPTOR sd = nullptr;
    Check(ConvertStringSecurityDescriptorToSecurityDescriptorW(L"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", SDDL_REVISION_1, &sd, nullptr), "ACL creation failed");
    SECURITY_ATTRIBUTES sa{ sizeof(sa),sd,FALSE };
    BOOL ok = CreateDirectoryW(p.c_str(), &sa); LocalFree(sd);
    Check(ok, "Secure directory creation failed (existing directory: remove or inspect manually)");
}
void Browser(bool install) {
    for (auto path : { L"SOFTWARE\\Policies\\Google\\Chrome",L"SOFTWARE\\Policies\\Microsoft\\Edge" }) {
        HKEY k{}; LONG r = install ? RegCreateKeyExW(HKEY_LOCAL_MACHINE, path, 0, nullptr, 0, KEY_SET_VALUE | KEY_WOW64_64KEY, nullptr, &k, nullptr) : RegOpenKeyExW(HKEY_LOCAL_MACHINE, path, 0, KEY_SET_VALUE | KEY_WOW64_64KEY, &k);
        if (!install && r == ERROR_FILE_NOT_FOUND)continue;
        Check(r == ERROR_SUCCESS, "Browser policy open failed");
        DWORD zero = 0; const wchar_t off[] = L"off";
        LONG a = install ? RegSetValueExW(k, L"BuiltInDnsClientEnabled", 0, REG_DWORD, reinterpret_cast<BYTE*>(&zero), sizeof(zero)) : RegDeleteValueW(k, L"BuiltInDnsClientEnabled");
        LONG b = install ? RegSetValueExW(k, L"DnsOverHttpsMode", 0, REG_SZ, reinterpret_cast<const BYTE*>(off), sizeof(off)) : RegDeleteValueW(k, L"DnsOverHttpsMode"); RegCloseKey(k);
        Check((a == ERROR_SUCCESS || (!install && a == ERROR_FILE_NOT_FOUND)) && (b == ERROR_SUCCESS || (!install && b == ERROR_FILE_NOT_FOUND)), "Browser policy update failed");
    }
}
SERVICE_STATUS_PROCESS Query(SC_HANDLE s) { SERVICE_STATUS_PROCESS p{}; DWORD n; Check(QueryServiceStatusEx(s, SC_STATUS_PROCESS_INFO, reinterpret_cast<BYTE*>(&p), sizeof(p), &n), "Service query failed"); return p; }
void WaitState(SC_HANDLE s, DWORD target) { for (int i = 0; i < 240; ++i) { auto p = Query(s); if (p.dwCurrentState == target)return; if (target == SERVICE_RUNNING && p.dwCurrentState == SERVICE_STOPPED)throw std::runtime_error("Service stopped; inspect agent.log"); Sleep(500); }throw std::runtime_error("Service state timeout"); }
void Stop(SC_HANDLE s) { if (Query(s).dwCurrentState == SERVICE_STOPPED)return; SERVICE_STATUS st{}; if (Query(s).dwCurrentState != SERVICE_STOP_PENDING)Check(ControlService(s, SERVICE_CONTROL_STOP, &st), "Stop failed"); WaitState(s, SERVICE_STOPPED); }
void CleanHosts() {
    wchar_t dir[MAX_PATH]; Check(GetSystemDirectoryW(dir, MAX_PATH) > 0, "System directory unavailable"); auto p = fs::path(dir) / L"drivers" / L"etc" / L"hosts";
    std::ifstream in(p, std::ios::binary); Check(bool(in), "Hosts read failed"); std::string old((std::istreambuf_iterator<char>(in)), {}), out; in.close(); bool inside = false, seen = false;
    Check(old.find('\0') == std::string::npos, "Unsupported hosts encoding");
    for (size_t pos = 0; pos < old.size();) { auto end = old.find('\n', pos); end = end == std::string::npos ? old.size() : end + 1; auto raw = old.substr(pos, end - pos), line = raw; while (!line.empty() && (line.back() == '\r' || line.back() == '\n'))line.pop_back(); if (line == "# BEGIN CLASSCONTROL") { Check(!inside && !seen, "Malformed hosts markers"); inside = seen = true; } else if (line == "# END CLASSCONTROL") { Check(inside, "Malformed hosts markers"); inside = false; } else if (!inside)out += raw; pos = end; }
    Check(!inside, "Incomplete hosts block"); if (old == out)return; auto tmp = p; tmp += L".ccmanager.tmp"; HANDLE h = CreateFileW(tmp.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr); Check(h != INVALID_HANDLE_VALUE, "Hosts temp creation failed"); DWORD n = 0; bool ok = WriteFile(h, out.data(), static_cast<DWORD>(out.size()), &n, nullptr) && n == out.size() && FlushFileBuffers(h); CloseHandle(h); if (ok)ok = ReplaceFileW(p.c_str(), tmp.c_str(), nullptr, 0, nullptr, nullptr); if (!ok)DeleteFileW(tmp.c_str()); Check(ok, "Hosts cleanup failed");
    auto dll = LoadLibraryW(L"dnsapi.dll"); if (dll) { auto f = reinterpret_cast<BOOL(WINAPI*)()>(GetProcAddress(dll, "DnsFlushResolverCache")); if (f)f(); FreeLibrary(dll); }
}
void Install() {
    auto src = Source(), bin = Folder(FOLDERID_ProgramFiles), data = Folder(FOLDERID_ProgramData); auto ini = src / L"installconfig.ini";
    Check(fs::is_regular_file(src / L"ClassControl.Agent.exe") && fs::is_regular_file(ini), "Agent or installconfig.ini missing");
    wchar_t url[4096]{}, token[4096]{}; GetPrivateProfileStringW(L"Server", L"url", L"", url, 4096, ini.c_str()); GetPrivateProfileStringW(L"Server", L"token", L"", token, 4096, ini.c_str()); Check(std::wstring(url).starts_with(L"https://") && *token && std::wstring(token) != L"YOUR_CLIENT_TOKEN", "Invalid installation configuration");
    Sc scm{ OpenSCManagerW(nullptr,nullptr,SC_MANAGER_ALL_ACCESS) }; Check(scm.h, "SCM open failed"); Sc existing{ OpenServiceW(scm.h,ServiceName,SERVICE_QUERY_STATUS) }; Check(!existing.h && GetLastError() == ERROR_SERVICE_DOES_NOT_EXIST, "Service already exists or cannot query");
    Check(!fs::exists(bin) && !fs::exists(data), "Existing installation directories; inspect before reinstall");
    SecureDirectory(bin); SecureDirectory(data); fs::create_directory(data / L"logs"); fs::copy_file(src / L"ClassControl.Agent.exe", bin / L"ClassControl.Agent.exe"); fs::copy_file(src / L"ClassControl.Manager.exe", bin / L"ClassControl.Manager.exe"); fs::copy_file(ini, data / L"config.ini");
    Browser(true); auto command = L"\"" + (bin / L"ClassControl.Agent.exe").wstring() + L"\" --service";
    Sc service{ CreateServiceW(scm.h,ServiceName,L"ClassControl Agent",SERVICE_ALL_ACCESS,SERVICE_WIN32_OWN_PROCESS,SERVICE_AUTO_START,SERVICE_ERROR_NORMAL,command.c_str(),nullptr,nullptr,nullptr,nullptr,nullptr) }; Check(service.h, "Service registration failed");
    SC_ACTION actions[] = { { SC_ACTION_RESTART,5000 },{ SC_ACTION_RESTART,5000 },{ SC_ACTION_RESTART,30000 } }; SERVICE_FAILURE_ACTIONSW failure{ 86400,nullptr,nullptr,3,actions }; Check(ChangeServiceConfig2W(service.h, SERVICE_CONFIG_FAILURE_ACTIONS, &failure), "Recovery configuration failed"); SERVICE_FAILURE_ACTIONS_FLAG flag{ TRUE }; Check(ChangeServiceConfig2W(service.h, SERVICE_CONFIG_FAILURE_ACTIONS_FLAG, &flag), "Recovery flag failed"); Check(StartServiceW(service.h, 0, nullptr), "Service start failed"); WaitState(service.h, SERVICE_RUNNING);
}
void Manage(int action) { Sc scm{ OpenSCManagerW(nullptr,nullptr,SC_MANAGER_CONNECT) }; Check(scm.h, "SCM open failed"); Sc s{ OpenServiceW(scm.h,ServiceName,SERVICE_ALL_ACCESS) }; if (action == 4) { if (s.h) { Stop(s.h); } else Check(GetLastError() == ERROR_SERVICE_DOES_NOT_EXIST, "Service query failed"); CleanHosts(); Browser(false); if (s.h)Check(DeleteService(s.h), "Service deletion failed"); auto bin = Folder(FOLDERID_ProgramFiles), data = Folder(FOLDERID_ProgramData); for (auto p : { bin / L"ClassControl.Agent.exe",bin / L"ClassControl.Manager.exe",data / L"config.ini",data / L"logs" / L"agent.log" }) { if (fs::exists(p)) { if (!DeleteFileW(p.c_str()))Check(MoveFileExW(p.c_str(), nullptr, MOVEFILE_DELAY_UNTIL_REBOOT), "File deletion failed"); } }for (auto p : { data / L"logs",data,bin }) { std::error_code ec; fs::remove(p, ec); }return; }Check(s.h, "Service not installed"); if (action == 2) { if (Query(s.h).dwCurrentState != SERVICE_RUNNING) { Check(StartServiceW(s.h, 0, nullptr), "Start failed"); WaitState(s.h, SERVICE_RUNNING); } } else Stop(s.h); }
void Refresh() { Sc scm{ OpenSCManagerW(nullptr,nullptr,SC_MANAGER_CONNECT) }; Sc s{ scm.h ? OpenServiceW(scm.h,ServiceName,SERVICE_QUERY_STATUS) : nullptr }; std::wstring t = L"Not installed / unavailable"; if (s.h) { auto state = Query(s.h).dwCurrentState; t = state == SERVICE_RUNNING ? L"Service running (check agent.log for server registration)" : state == SERVICE_STOPPED ? L"Service stopped" : L"Service transitioning"; }SetWindowTextW(statusBox, t.c_str()); }
LRESULT CALLBACK WindowProc(HWND w, UINT m, WPARAM a, LPARAM b) { if (m == WM_CREATE) { statusBox = CreateWindowW(L"STATIC", L"", WS_CHILD | WS_VISIBLE, 15, 15, 490, 45, w, nullptr, nullptr, nullptr); const wchar_t* names[] = { L"Install",L"Start",L"Stop",L"Uninstall",L"Refresh" }; for (int i = 0; i < 5; ++i)CreateWindowW(L"BUTTON", names[i], WS_CHILD | WS_VISIBLE, 15 + i * 98, 75, 92, 32, w, reinterpret_cast<HMENU>(static_cast<INT_PTR>(i + 1)), nullptr, nullptr); try { Refresh(); } catch (...) {}return 0; }if (m == WM_COMMAND) { int id = LOWORD(a); try { if (id == 1)Install(); else if (id >= 2 && id <= 4) { if (id == 4 && MessageBoxW(w, L"Remove service, ClassControl DNS policies and configuration?", L"Confirm", MB_YESNO) != IDYES)return 0; Manage(id); }Refresh(); } catch (const std::exception& e) { MessageBoxA(w, e.what(), "ClassControl error (partial install may require uninstall)", MB_ICONERROR); try { Refresh(); } catch (...) {} }return 0; }if (m == WM_DESTROY) { PostQuitMessage(0); return 0; }return DefWindowProcW(w, m, a, b); }
int WINAPI wWinMain(_In_ HINSTANCE h, _In_opt_ HINSTANCE hPrevInstance, _In_ PWSTR lpCmdLine, _In_ int show) { WNDCLASSW c{}; c.lpfnWndProc = WindowProc; c.hInstance = h; c.lpszClassName = L"ClassControlManager"; c.hCursor = LoadCursor(nullptr, IDC_ARROW); c.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1); RegisterClassW(&c); HWND w = CreateWindowW(c.lpszClassName, L"ClassControl Manager", WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU, CW_USEDEFAULT, CW_USEDEFAULT, 535, 165, nullptr, nullptr, h, nullptr); if (!w)return 1; ShowWindow(w, show); MSG msg; while (GetMessageW(&msg, nullptr, 0, 0) > 0) { TranslateMessage(&msg); DispatchMessageW(&msg); }return 0; }
