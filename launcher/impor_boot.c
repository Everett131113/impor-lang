// Impor 原生启动器（5.16.1）
//
// 只做一件事：把 pythonw.exe + launcher\impor_open.py + 拖进来的参数拉起来，然后立刻退出。
// 相比 .NET 版启动器（约 0.3s 冷启动）和 PyInstaller 单文件版（要解包 40MB+，10s 起），
// 原生 exe 自身开销约 3~8ms，是启动链路上最不值钱但最容易省掉的一环。
//
// 编译（MinGW）：
//   windres icon.rc -O coff -o icon.res
//   gcc -O2 -municode -mwindows impor_boot.c icon.res -o "Impor.exe"
//
// 查找 pythonw 的顺序：
//   1) 环境变量 IMPOR_PYTHONW
//   2) <根>\launcher\impor_python.txt 的第一行有效路径
//   3) 常见安装位置
//   4) PATH 里的 pythonw.exe

#include <windows.h>
#include <stdio.h>
#include <wchar.h>

#define MAXP 1024

static void dir_of(const wchar_t *path, wchar_t *out, int cap)
{
    wcsncpy(out, path, cap - 1);
    out[cap - 1] = 0;
    wchar_t *p = wcsrchr(out, L'\\');
    if (p) *p = 0;
}

static int file_exists(const wchar_t *p)
{
    DWORD a = GetFileAttributesW(p);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

static int try_file(const wchar_t *p, wchar_t *out, int cap)
{
    if (p && p[0] && file_exists(p)) {
        wcsncpy(out, p, cap - 1);
        out[cap - 1] = 0;
        return 1;
    }
    return 0;
}

static int find_pythonw(const wchar_t *root, wchar_t *out, int cap)
{
    wchar_t buf[MAXP];

    // 1) 环境变量
    DWORD n = GetEnvironmentVariableW(L"IMPOR_PYTHONW", buf, MAXP);
    if (n > 0 && n < MAXP && try_file(buf, out, cap)) return 1;

    // 2) launcher\impor_python.txt 第一行有效路径
    swprintf(buf, MAXP, L"%s\\launcher\\impor_python.txt", root);
    FILE *f = _wfopen(buf, L"r, ccs=UTF-8");
    if (f) {
        wchar_t line[MAXP];
        while (fgetws(line, MAXP, f)) {
            size_t len = wcslen(line);
            while (len && (line[len - 1] == L'\n' || line[len - 1] == L'\r' ||
                           line[len - 1] == L' ' || line[len - 1] == L'\t'))
                line[--len] = 0;
            if (len == 0 || line[0] == L'#') continue;
            if (try_file(line, out, cap)) { fclose(f); return 1; }
        }
        fclose(f);
    }

    // 3) 常见安装位置
    const wchar_t *fixed[] = {
        L"D:\\编程软件\\python3.11\\pythonw.exe",
        L"D:\\编程软件\\python3.10\\pythonw.exe",
        L"C:\\Python311\\pythonw.exe",
        L"C:\\Python310\\pythonw.exe",
    };
    for (int i = 0; i < (int)(sizeof(fixed) / sizeof(fixed[0])); i++)
        if (try_file(fixed[i], out, cap)) return 1;

    wchar_t local[MAXP];
    DWORD m = GetEnvironmentVariableW(L"LOCALAPPDATA", local, MAXP);
    if (m > 0 && m < MAXP) {
        const wchar_t *vers[] = { L"Python313", L"Python312", L"Python311", L"Python310", L"Python39" };
        for (int i = 0; i < 5; i++) {
            swprintf(buf, MAXP, L"%s\\Programs\\%s\\pythonw.exe", local, vers[i]);
            if (try_file(buf, out, cap)) return 1;
        }
    }

    // 4) PATH
    wchar_t path[MAXP * 4];
    DWORD k = GetEnvironmentVariableW(L"PATH", path, MAXP * 4);
    if (k > 0 && k < MAXP * 4) {
        wchar_t *p = path;
        while (p && *p) {
            wchar_t *semi = wcschr(p, L';');
            if (semi) *semi = 0;
            if (*p) {
                swprintf(buf, MAXP, L"%s\\pythonw.exe", p);
                if (try_file(buf, out, cap)) return 1;
            }
            p = semi ? semi + 1 : NULL;
        }
    }
    return 0;
}

static void append_arg(wchar_t *dst, int cap, const wchar_t *arg)
{
    size_t used = wcslen(dst);
    if (used + 4 >= (size_t)cap) return;
    dst[used++] = L' ';
    dst[used++] = L'"';
    dst[used] = 0;
    // 路径里极少出现双引号；出现就转义成 \"（Windows 命令行规则）
    for (const wchar_t *p = arg; *p && used + 3 < (size_t)cap; p++) {
        if (*p == L'"') dst[used++] = L'\\';
        dst[used++] = *p;
    }
    dst[used++] = L'"';
    dst[used] = 0;
}

int wmain(int argc, wchar_t **argv)
{
    wchar_t exe[MAXP];
    GetModuleFileNameW(NULL, exe, MAXP);
    wchar_t root[MAXP];
    dir_of(exe, root, MAXP);

    // 允许启动器放在根目录，也允许放在 launcher\ 里
    wchar_t bridge[MAXP];
    swprintf(bridge, MAXP, L"%s\\launcher\\impor_open.py", root);
    if (!file_exists(bridge)) {
        wchar_t alt[MAXP];
        swprintf(alt, MAXP, L"%s\\impor_open.py", root);
        if (file_exists(alt)) {
            wcscpy(bridge, alt);
            dir_of(root, root, MAXP);      // 退回上一级当根
        } else {
            MessageBoxW(NULL,
                        L"没找到 launcher\\impor_open.py。\n请确认 Impor 目录是完整的。",
                        L"Impor", MB_OK | MB_ICONERROR);
            return 2;
        }
    }

    wchar_t py[MAXP];
    if (!find_pythonw(root, py, MAXP)) {
        MessageBoxW(NULL,
                    L"没找到 pythonw.exe。\n\n"
                    L"请在 launcher\\impor_python.txt 里写入它的完整路径，例如：\n"
                    L"D:\\编程软件\\python3.11\\pythonw.exe\n\n"
                    L"或设置环境变量 IMPOR_PYTHONW。",
                    L"Impor", MB_OK | MB_ICONERROR);
        return 3;
    }

    wchar_t cmd[MAXP * 6];
    // -S：跳过 site 初始化。这台机器上 site-packages 里的 .pth（可编辑安装的
    // impor-lang、matplotlib 命名空间包）每次启动要多花约 0.4s；
    // 编辑器只依赖标准库，先把窗口画出来，再在后台线程里手工补回 site。
    swprintf(cmd, MAXP * 6, L"\"%s\" -S \"%s\"", py, bridge);
    for (int i = 1; i < argc; i++) append_arg(cmd, MAXP * 6, argv[i]);

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    ZeroMemory(&pi, sizeof(pi));

    if (!CreateProcessW(NULL, cmd, NULL, NULL, FALSE,
                        CREATE_NO_WINDOW,
                        NULL, root, &si, &pi)) {
        wchar_t msg[MAXP];
        swprintf(msg, MAXP, L"启动 Impor 失败（错误码 %lu）。\n\n%s", GetLastError(), cmd);
        MessageBoxW(NULL, msg, L"Impor", MB_OK | MB_ICONERROR);
        return 4;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}