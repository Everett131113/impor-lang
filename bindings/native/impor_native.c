/* impor_native.c —— Impor 的 A 档薄 C 绑定层（v5.8.0）
 *
 * 用途：把「系统级但 FFI 直调太麻烦」的能力收成一个 dll，供 Impor 用 ffi_call 调用。
 * 覆盖：文件对话框 / 剪贴板 / 全屏截图(BMP) / 串口 / 托盘气泡通知。
 *
 * 约定（对所有导出函数）：
 *   - 字符串入参一律 UTF-8，内部转 UTF-16 再调 Win32 W 版；
 *   - 字符串出参由调用方给缓冲区(out, outsz)，本 dll 负责 UTF-8 编码后写入；
 *   - 返回 int：1 = 成功 / 0 = 失败或用户取消；读取类返回字节数或 -1。
 *
 * 构建（随包 tcc，无需 MSVC；tcc 自带的 windows.h 过于精简，本文件自带声明）：
 *   x86_64-win32-tcc.exe -shared -rdynamic -o impor_native.dll impor_native.c ^
 *       kernel32.def user32.def gdi32.def comdlg32.def shell32.def
 * 注意：-rdynamic 不能省，否则 dll 能加载但导出符号查不到（function not found）。
 */

/* ============ 最小 Win32 声明（不依赖 windows.h） ============ */

typedef void *HANDLE;
typedef void *HWND;
typedef void *HDC;
typedef void *HBITMAP;
typedef void *HGDIOBJ;
typedef void *HGLOBAL;
typedef void *HINSTANCE;
typedef void *PVOID;
typedef unsigned int DWORD;
typedef unsigned int UINT;
typedef unsigned short WORD;
typedef unsigned char BYTE;
typedef unsigned short WCHAR;
typedef int BOOL;
typedef long long LPARAM;
typedef long long LRESULT;

#define CP_UTF8 65001
#define STD_OUTPUT_HANDLE 4294967285u   /* (DWORD)-11 */
#define CF_UNICODETEXT 13
#define GENERIC_READ 0x80000000
#define GENERIC_WRITE 0x40000000
#define OPEN_EXISTING 3
#define CREATE_ALWAYS 2
#define FILE_ATTRIBUTE_NORMAL 0x80
#define GMEM_FIXED 0
#define GMEM_MOVEABLE 0x0002
#define SM_CXSCREEN 0
#define SM_CYSCREEN 1
#define SRCCOPY 0x00CC0020
#define BI_RGB 0
#define DIB_RGB_COLORS 0
#define HWND_MESSAGE ((HWND)(-3))

BOOL MultiByteToWideChar(UINT, DWORD, const char *, int, WCHAR *, int);
int WideCharToMultiByte(UINT, DWORD, const WCHAR *, int, char *, int, const char *, int *);
HANDLE CreateFileW(const WCHAR *, DWORD, DWORD, PVOID, DWORD, DWORD, HANDLE);
BOOL WriteFile(HANDLE, const void *, DWORD, DWORD *, PVOID);
HANDLE GetStdHandle(unsigned int);
BOOL ReadFile(HANDLE, void *, DWORD, DWORD *, PVOID);
BOOL CloseHandle(HANDLE);
HGLOBAL GlobalAlloc(UINT, unsigned long long);
PVOID GlobalLock(HGLOBAL);
BOOL GlobalUnlock(HGLOBAL);
HGLOBAL GlobalFree(HGLOBAL);
void Sleep(DWORD);
DWORD GetTickCount(void);
BOOL GetCommState(HANDLE, void *);
BOOL SetCommState(HANDLE, void *);

HWND GetForegroundWindow(void);
HWND CreateWindowExW(DWORD, const WCHAR *, const WCHAR *, DWORD,
    int, int, int, int, HWND, HANDLE, HINSTANCE, PVOID);
BOOL DestroyWindow(HWND);
HDC GetDC(HWND);
int ReleaseDC(HWND, HDC);
int GetSystemMetrics(int);
BOOL OpenClipboard(HWND);
BOOL CloseClipboard(void);
BOOL EmptyClipboard(void);
HANDLE GetClipboardData(UINT);
HANDLE SetClipboardData(UINT, HANDLE);
BOOL IsClipboardFormatAvailable(UINT);

HDC CreateCompatibleDC(HDC);
HBITMAP CreateCompatibleBitmap(HDC, int, int);
HGDIOBJ SelectObject(HDC, HGDIOBJ);
BOOL BitBlt(HDC, int, int, int, int, HDC, int, int, DWORD);
int GetDIBits(HDC, HBITMAP, UINT, UINT, PVOID, PVOID, UINT);
BOOL DeleteObject(HGDIOBJ);
BOOL DeleteDC(HDC);

BOOL GetOpenFileNameW(void *);
BOOL GetSaveFileNameW(void *);
BOOL Shell_NotifyIconW(DWORD, void *);

/* 简易字符串（tcc 的 string.h 可用，但这里只用最小实现） */
void *memcpy(void *, const void *, unsigned long long);
void *memset(void *, int, unsigned long long);
unsigned long long strlen(const char *);

#define IMPOR_NATIVE_VER 580

/* ============ 编码转换 ============ */

static int u2w(const char *s, WCHAR *w, int wmax) {
    if (!s) s = "";
    return MultiByteToWideChar(CP_UTF8, 0, s, -1, w, wmax);
}

static int w2u(const WCHAR *w, char *u, int umax) {
    if (!w) w = (const WCHAR *)"";
    return WideCharToMultiByte(CP_UTF8, 0, w, -1, u, umax, 0, 0);
}

/* UTF-8 的 "标题|过滤器|..." -> OPENFILENAME 需要的双 NUL 宽串 */
static void make_filter(const char *utf8, WCHAR *w, int wmax) {
    int i = 0, j = 0;
    if (!utf8 || !utf8[0]) {
        w[0] = 0;
        w[1] = 0;
        return;
    }
    while (utf8[i] && j < wmax - 2) {
        if (utf8[i] == '|') {
            w[j++] = 0;
            i++;
            continue;
        }
        {
            int n = MultiByteToWideChar(CP_UTF8, 0, utf8 + i, 1, w + j, 1);
            unsigned char c = (unsigned char)utf8[i];
            int step = 1;
            if (n <= 0) break;
            if (c >= 0xF0) step = 4;
            else if (c >= 0xE0) step = 3;
            else if (c >= 0xC0) step = 2;
            i += step;
            j += n;
        }
    }
    w[j] = 0;
    if (j + 1 < wmax) w[j + 1] = 0;
}

/* ============ 文件对话框 ============ */

typedef struct {
    DWORD lStructSize;
    HWND hwndOwner;
    HINSTANCE hInstance;
    const WCHAR *lpstrFilter;
    WCHAR *lpstrCustomFilter;
    DWORD nMaxCustFilter;
    DWORD nFilterIndex;
    WCHAR *lpstrFile;
    DWORD nMaxFile;
    WCHAR *lpstrFileTitle;
    DWORD nMaxFileTitle;
    const WCHAR *lpstrInitialDir;
    const WCHAR *lpstrTitle;
    DWORD Flags;
    WORD nFileOffset;
    WORD nFileExtension;
    const WCHAR *lpstrDefExt;
    LPARAM lCustData;
    PVOID lpfnHook;
    const WCHAR *lpTemplateName;
    PVOID pvReserved;
    DWORD dwReserved;
    DWORD FlagsEx;
} OFNW;

#define OFN_OVERWRITEPROMPT 0x00000002
#define OFN_HIDEREADONLY 0x00000004
#define OFN_NOCHANGEDIR 0x00000008
#define OFN_PATHMUSTEXIST 0x00000800
#define OFN_FILEMUSTEXIST 0x00001000
#define OFN_EXPLORER 0x00080000

int im_open_file(const char *title, const char *filter, char *out, int outsz) {
    OFNW o;
    WCHAR wfile[1024];
    WCHAR wfilter[1024];
    WCHAR wtitle[256];
    memset(&o, 0, sizeof(o));
    memset(wfile, 0, sizeof(wfile));
    u2w(title, wtitle, 256);
    make_filter(filter, wfilter, 1024);
    o.lStructSize = sizeof(o);
    o.hwndOwner = GetForegroundWindow();
    o.lpstrFilter = wfilter;
    o.lpstrFile = wfile;
    o.nMaxFile = 1024;
    o.lpstrTitle = title ? wtitle : 0;
    o.Flags = OFN_EXPLORER | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST
            | OFN_HIDEREADONLY | OFN_NOCHANGEDIR;
    if (!GetOpenFileNameW(&o) || !out || outsz <= 0) return 0;
    if (w2u(wfile, out, outsz) <= 0) return 0;
    return 1;
}

int im_save_file(const char *title, const char *filter, const char *default_name,
                 char *out, int outsz) {
    OFNW o;
    WCHAR wfile[1024];
    WCHAR wfilter[1024];
    WCHAR wtitle[256];
    int i;
    memset(&o, 0, sizeof(o));
    memset(wfile, 0, sizeof(wfile));
    u2w(title, wtitle, 256);
    make_filter(filter, wfilter, 1024);
    if (default_name && default_name[0]) {
        WCHAR tmp[256];
        u2w(default_name, tmp, 256);
        for (i = 0; i < 255 && tmp[i]; i++) wfile[i] = tmp[i];
    }
    o.lStructSize = sizeof(o);
    o.hwndOwner = GetForegroundWindow();
    o.lpstrFilter = wfilter;
    o.lpstrFile = wfile;
    o.nMaxFile = 1024;
    o.lpstrTitle = title ? wtitle : 0;
    o.Flags = OFN_EXPLORER | OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST
            | OFN_HIDEREADONLY | OFN_NOCHANGEDIR;
    if (!GetSaveFileNameW(&o) || !out || outsz <= 0) return 0;
    if (w2u(wfile, out, outsz) <= 0) return 0;
    return 1;
}

/* ============ 剪贴板 ============ */

int im_clip_set(const char *text) {
    WCHAR wbuf[4096];
    int n, bytes, ok = 0;
    HGLOBAL g;
    PVOID p;
    if (!text) return 0;
    n = u2w(text, wbuf, 4096);
    if (n <= 0) return 0;
    bytes = n * (int)sizeof(WCHAR);
    if (!OpenClipboard(0)) return 0;
    EmptyClipboard();
    g = GlobalAlloc(GMEM_MOVEABLE, (unsigned long long)bytes);
    if (g) {
        p = GlobalLock(g);
        if (p) {
            memcpy(p, wbuf, (unsigned long long)bytes);
            GlobalUnlock(g);
            if (SetClipboardData(CF_UNICODETEXT, g)) ok = 1;
        }
    }
    CloseClipboard();
    return ok;
}

int im_clip_get(char *out, int outsz) {
    HGLOBAL g;
    WCHAR *p;
    int n = 0;
    if (!out || outsz <= 0) return -1;
    if (!OpenClipboard(0)) return -1;
    if (IsClipboardFormatAvailable(CF_UNICODETEXT)) {
        g = (HGLOBAL)GetClipboardData(CF_UNICODETEXT);
        if (g) {
            p = (WCHAR *)GlobalLock(g);
            if (p) {
                n = w2u(p, out, outsz) - 1;
                GlobalUnlock(g);
            }
        }
    }
    CloseClipboard();
    return n;
}

/* ============ 全屏截图 -> BMP ============ */

static int write_file_w(const WCHAR *path, const void *data, int size) {
    HANDLE h;
    DWORD written = 0;
    int ok = 0;
    h = CreateFileW(path, GENERIC_WRITE, 0, 0, CREATE_ALWAYS,
                    FILE_ATTRIBUTE_NORMAL, 0);
    if (h == (HANDLE)(-1)) return 0;
    if (WriteFile(h, data, (DWORD)size, &written, 0) && (int)written == size) ok = 1;
    CloseHandle(h);
    return ok;
}

int im_screenshot(const char *path) {
    HDC screen, mem, dc;
    HBITMAP bmp, old;
    int w, h, row, img_size, total, ok = 0, lines;
    unsigned char *file_buf;
    unsigned char *bits;
    unsigned char *bi;
    int *hdr;
    WCHAR wpath[1024];

    w = GetSystemMetrics(SM_CXSCREEN);
    h = GetSystemMetrics(SM_CYSCREEN);
    if (w <= 0 || h <= 0) return 0;
    screen = GetDC(0);
    if (!screen) return 0;
    mem = CreateCompatibleDC(screen);
    bmp = CreateCompatibleBitmap(screen, w, h);
    old = (HBITMAP)SelectObject(mem, bmp);
    BitBlt(mem, 0, 0, w, h, screen, 0, 0, SRCCOPY);

    row = ((w * 32 + 31) / 32) * 4;
    img_size = row * h;
    total = 54 + img_size;
    file_buf = (unsigned char *)GlobalAlloc(GMEM_FIXED, (unsigned long long)total);
    if (file_buf) {
        bits = (unsigned char *)GlobalAlloc(GMEM_FIXED, (unsigned long long)img_size);
        bi = (unsigned char *)GlobalAlloc(GMEM_FIXED, 40 + 1024);
        if (bits && bi) {
            memset(file_buf, 0, 54);
            file_buf[0] = 'B';
            file_buf[1] = 'M';
            *(int *)(file_buf + 2) = total;
            *(int *)(file_buf + 10) = 54;

            memset(bi, 0, 40 + 1024);
            hdr = (int *)bi;
            hdr[0] = 40;
            hdr[1] = w;
            hdr[2] = -h;
            *(short *)(bi + 12) = 1;
            *(short *)(bi + 14) = 32;
            hdr[4] = BI_RGB;
            hdr[5] = img_size;

            dc = GetDC(0);
            lines = GetDIBits(dc, bmp, 0, (UINT)h, bits, bi, DIB_RGB_COLORS);
            ReleaseDC(0, dc);
            if (lines == h) {
                memcpy(file_buf + 14, bi, 40);
                memcpy(file_buf + 54, bits, (unsigned long long)img_size);
                u2w(path, wpath, 1024);
                ok = write_file_w(wpath, file_buf, total);
            }
        }
        if (bits) GlobalFree((HGLOBAL)bits);
        if (bi) GlobalFree((HGLOBAL)bi);
        GlobalFree((HGLOBAL)file_buf);
    }
    SelectObject(mem, old);
    DeleteObject(bmp);
    DeleteDC(mem);
    ReleaseDC(0, screen);
    return ok;
}

/* ============ 串口 ============ */

typedef struct {
    DWORD DCBlength;
    DWORD BaudRate;
    DWORD fFlags;
    WORD wReserved;
    WORD XonLim;
    WORD XoffLim;
    BYTE ByteSize;
    BYTE Parity;
    BYTE StopBits;
    char XonChar;
    char XoffChar;
    char ErrorChar;
    char EofChar;
    char EvtChar;
    WORD wReserved1;
} DCBX;

int im_serial_open(const char *port, int baud) {
    WCHAR wport[256];
    char full[300];
    int i = 0;
    HANDLE h;
    DCBX dcb;
    if (!port || !port[0]) return 0;
    if (port[0] != '\\') {
        full[0] = '\\'; full[1] = '\\'; full[2] = '.'; full[3] = '\\';
        i = 4;
    }
    {
        int k = 0;
        while (port[k] && i < 250) full[i++] = port[k++];
    }
    full[i] = 0;
    u2w(full, wport, 256);
    h = CreateFileW(wport, GENERIC_READ | GENERIC_WRITE, 0, 0, OPEN_EXISTING, 0, 0);
    if (h == (HANDLE)(-1)) return 0;
    if (baud > 0) {
        memset(&dcb, 0, sizeof(dcb));
        dcb.DCBlength = sizeof(dcb);
        if (GetCommState(h, &dcb)) {
            dcb.BaudRate = (DWORD)baud;
            dcb.fFlags = 0x1011;      /* binary + DTR/RTS enable */
            dcb.ByteSize = 8;
            dcb.Parity = 0;
            dcb.StopBits = 0;
            SetCommState(h, &dcb);
        }
    }
    return (int)(long long)h;
}

int im_serial_write(int h, const char *data, int n) {
    DWORD written = 0;
    if (!h || !data || n <= 0) return 0;
    if (!WriteFile((HANDLE)(long long)h, data, (DWORD)n, &written, 0)) return 0;
    return (int)written;
}

int im_serial_read(int h, char *out, int outsz, int timeout_ms) {
    DWORD got = 0, t0;
    if (!h || !out || outsz <= 0) return 0;
    t0 = GetTickCount();
    while (1) {
        if (ReadFile((HANDLE)(long long)h, out, (DWORD)outsz, &got, 0) && got > 0)
            return (int)got;
        if ((int)(GetTickCount() - t0) >= timeout_ms) return 0;
        Sleep(10);
    }
}

void im_serial_close(int h) {
    if (h) CloseHandle((HANDLE)(long long)h);
}

/* ============ 托盘气泡通知（一次性） ============ */

typedef struct {
    DWORD cbSize;
    HWND hWnd;
    UINT uID;
    UINT uFlags;
    UINT uCallbackMessage;
    PVOID hIcon;
    WCHAR szTip[64];
    DWORD dwState;
    DWORD dwStateMask;
    WCHAR szInfo[256];
    UINT uTimeoutOrVersion;
    WCHAR szInfoTitle[64];
    DWORD dwInfoFlags;
} NICW;

#define NIM_ADD 0
#define NIM_DELETE 2
#define NIF_INFO 0x10
#define NIIF_INFO 1

int im_toast(const char *title, const char *msg, int seconds) {
    HWND w;
    NICW n;
    int i;
    if (seconds <= 0) seconds = 8;
    w = CreateWindowExW(0, L"Message", L"", 0, 0, 0, 0, 0, HWND_MESSAGE,
                        0, 0, 0);
    if (!w) return 0;
    memset(&n, 0, sizeof(n));
    n.cbSize = sizeof(n);
    n.hWnd = w;
    n.uID = 1;
    n.uFlags = NIF_INFO;
    u2w(title, n.szInfoTitle, 64);
    u2w(msg, n.szInfo, 256);
    n.dwInfoFlags = NIIF_INFO;
    n.uTimeoutOrVersion = 10000;
    if (!Shell_NotifyIconW(NIM_ADD, &n)) {
        DestroyWindow(w);
        return 0;
    }
    /* 没有消息循环：阻塞等气泡显示完再撤图标 */
    for (i = 0; i < seconds; i++) Sleep(1000);
    Shell_NotifyIconW(NIM_DELETE, &n);
    DestroyWindow(w);
    return 1;
}

/* ============ 文本文件总线（WebView2 宿主与 Impor 之间通信） ============ */

#define GENERIC_APPEND 0x0004
#define FILE_SHARE_RW (0x00000001 | 0x00000002)
#define OPEN_ALWAYS 4
#define FILE_BEGIN 0

DWORD SetFilePointer(HANDLE, long, long *, DWORD);

int im_file_append(const char *path, const char *text) {
    WCHAR wpath[1024];
    HANDLE h;
    DWORD written = 0;
    int len = 0;
    if (!path || !text) return 0;
    u2w(path, wpath, 1024);
    h = CreateFileW(wpath, GENERIC_APPEND, FILE_SHARE_RW, 0, OPEN_ALWAYS,
                    FILE_ATTRIBUTE_NORMAL, 0);
    if (h == (HANDLE)(-1)) return 0;
    while (text[len]) len++;
    WriteFile(h, text, (DWORD)len, &written, 0);
    WriteFile(h, "\r\n", 2, &written, 0);
    CloseHandle(h);
    return 1;
}

int im_file_read_from(const char *path, int offset, char *out, int outsz) {
    WCHAR wpath[1024];
    HANDLE h;
    DWORD got = 0;
    long lo = (long)offset;
    if (!path || !out || outsz <= 1) return 0;
    u2w(path, wpath, 1024);
    h = CreateFileW(wpath, GENERIC_READ, FILE_SHARE_RW, 0, OPEN_EXISTING,
                    FILE_ATTRIBUTE_NORMAL, 0);
    if (h == (HANDLE)(-1)) return 0;
    SetFilePointer(h, lo, 0, FILE_BEGIN);
    if (ReadFile(h, out, (DWORD)(outsz - 1), &got, 0)) {
        out[got] = 0;
    } else {
        got = 0;
        out[0] = 0;
    }
    CloseHandle(h);
    return (int)got;
}

/* 增量读文件并直接把内容打到标准输出（按控制台代码页转码），返回新的读取偏移。
 * 专门给 AOT 用：native 后端没有 ffi_alloc / ffi_read_str，拿不到缓冲区就只能走这里。
 * 单次最多读 2000 字节；切点会避开半个 UTF-8 字符（优先切在最后一个换行后）。 */
int im_file_read_print(const char *path, int offset, int outsz) {
    WCHAR wpath[1024];
    WCHAR wbuf[2600];
    char abuf[2600];
    char raw[2001];
    HANDLE h;
    HANDLE so;
    DWORD got = 0;
    DWORD wrote = 0;
    long lo = (long)offset;
    int n, wlen, keep;
    if (!path) return -1;
    if (outsz <= 0 || outsz > 2000) outsz = 2000;
    u2w(path, wpath, 1024);
    h = CreateFileW(wpath, GENERIC_READ, FILE_SHARE_RW, 0, OPEN_EXISTING,
                    FILE_ATTRIBUTE_NORMAL, 0);
    if (h == (HANDLE)(-1)) return -1;
    SetFilePointer(h, lo, 0, FILE_BEGIN);
    if (!ReadFile(h, raw, (DWORD)outsz, &got, 0)) got = 0;
    CloseHandle(h);
    if (got == 0) return (int)offset;
    keep = (int)got;
    while (keep > 0 && raw[keep - 1] != '\n') keep--;
    if (keep > 0) {
        got = (DWORD)keep;                       /* 只输出到最后一个换行 */
    } else {
        int end = (int)got;                      /* 没有换行：退到字符边界 */
        while (end > 0 && ((unsigned char)raw[end - 1] & 0xC0) == 0x80) end--;
        if (end > 0) end--;
        got = (DWORD)end;
        if (got == 0) return (int)offset;
    }
    n = MultiByteToWideChar(CP_UTF8, 0, raw, (int)got, wbuf, 2599);
    if (n <= 0) return (int)offset;
    wbuf[n] = 0;
    wlen = WideCharToMultiByte(0, 0, wbuf, n, abuf, 2599, 0, 0);   /* 0 = CP_ACP */
    if (wlen <= 0) return (int)offset;
    so = GetStdHandle(STD_OUTPUT_HANDLE);
    WriteFile(so, abuf, (DWORD)wlen, &wrote, 0);
    return (int)offset + (int)got;
}

/* ============ 版本 ============ */

int im_version(void) {
    return IMPOR_NATIVE_VER;
}
