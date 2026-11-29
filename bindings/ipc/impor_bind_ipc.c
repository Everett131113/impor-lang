/* Impor 绑定：命名管道 IPC（v5.10.0）
 *
 * 为什么需要它：5.8 的 WebView2 外壳用「文件总线 + 宿主 200ms 轮询」通信，
 * 延迟肉眼可见、还要清文件、并且两个进程靠约定好的 txt 路径耦合。
 * 命名管道是 Windows 自带的进程间通道：一条连接、双向、按字节流即时到达，
 * 不需要定时器，也不需要第三方 DLL。
 *
 * 编译：
 *   gcc -shared -O2 -o impor_bind_ipc.dll impor_bind_ipc.c
 *
 * 导出（约定：name 是管道名，不带前缀时自动补 \\.\pipe\）：
 *   int  impor_ipc_open(cstr name, int timeout_ms)   → 连接 id（>0），失败 <0
 *   int  impor_ipc_write(int id, cstr utf8)          → 写入字节数，失败 <0
 *   int  impor_ipc_write_line(int id, cstr utf8)      → 自动补 '\n'
 *   int  impor_ipc_poll(int id, int timeout_ms)       → 就绪行数；0 超时；<0 已关闭
 *   cstr impor_ipc_line(int id)                       → 取一行（不含换行），没有返回 ""
 *   int  impor_ipc_lines(int id)                      → 队列里还有几行
 *   int  impor_ipc_closed(int id)                     → 对端是否已关闭
 *   int  impor_ipc_close(int id)                      → 关闭
 *   int  impor_ipc_close_all()                        → 全关
 *   cstr impor_ipc_last_error()                       → 最近一次失败原因
 *
 * 为什么不启读取线程（踩过的坑）：
 *   CreateFileA 打开的是**同步**句柄，一个同步句柄上同时挂一个阻塞 ReadFile，
 *   后续 WriteFile 会排在同一个文件对象的 I/O 队列后面 → 双方互等，直接死锁
 *   （实测：写一个 "hello" 就永久卡住，CPU 占用 0，进程挂在 WriteFile 里）。
 *   这里改成「PeekNamedPipe 查可读字节 → 只读已就绪的字节」，全程不阻塞读；
 *   poll 的超时用 1ms 的 Sleep 循环实现，UI 消息总线够用，也不会出现同步 I/O 排队。
 *
 * 其他约定：
 * - 传输按 UTF-8 文本处理（Impor 字符串装不下 NUL），二进制请走文件。
 * - 单进程最多 8 条连接；单行超过 64KB 视为协议错误并丢弃。
 * - 行分隔符 \n，兼容 \r\n。
 */
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_PIPES 8
#define MAX_LINE (64 * 1024)
#define MAX_BUF (256 * 1024)

typedef struct {
    int used;
    int role;                     /* 0 = 客户端(open)，1 = 服务端(serve) */
    HANDLE h;
    CRITICAL_SECTION lock;        /* 保护 buf 与队列 */
    char *buf;                    /* 未切完的字节 */
    size_t len, cap;
    char **lines;
    int nlines, cap_lines;
    int eof;
    char err[256];
} Pipe;

static Pipe g_pipes[MAX_PIPES];
static char g_last[512];
static char g_line[MAX_LINE + 8];
static CRITICAL_SECTION g_line_lock;
static LONG g_init = 0;

static void set_last(const char *msg)
{
    if (!msg) msg = "";
    strncpy(g_last, msg, sizeof(g_last) - 1);
    g_last[sizeof(g_last) - 1] = '\0';
}

const char *impor_ipc_last_error(void)
{
    return g_last;
}

static void ensure_init(void)
{
    if (InterlockedCompareExchange(&g_init, 1, 0) == 0) {
        InitializeCriticalSection(&g_line_lock);
    }
}

static Pipe *get_pipe(int id)
{
    if (id < 1 || id > MAX_PIPES) return NULL;
    if (!g_pipes[id - 1].used) return NULL;
    return &g_pipes[id - 1];
}

static void queue_push(Pipe *ps, const char *s, size_t n)
{
    if (ps->nlines >= ps->cap_lines) {
        int ncap = ps->cap_lines ? ps->cap_lines * 2 : 16;
        char **nl = (char **)realloc(ps->lines, (size_t)ncap * sizeof(char *));
        if (!nl) return;
        ps->lines = nl;
        ps->cap_lines = ncap;
    }
    ps->lines[ps->nlines] = (char *)malloc(n + 1);
    if (!ps->lines[ps->nlines]) return;
    if (n) memcpy(ps->lines[ps->nlines], s, n);
    ps->lines[ps->nlines][n] = '\0';
    ps->nlines++;
}

/* 把缓冲区里所有完整的行搬进队列（调用方已持锁） */
static void drain_lines(Pipe *ps)
{
    size_t start = 0, i;
    for (i = 0; i < ps->len; i++) {
        if (ps->buf[i] == '\n') {
            size_t n = i - start;
            if (n > 0 && ps->buf[start + n - 1] == '\r') n--;   /* 容忍 CRLF */
            if (n > 0) queue_push(ps, ps->buf + start, n);
            start = i + 1;
        }
    }
    if (start > 0) {
        memmove(ps->buf, ps->buf + start, ps->len - start);
        ps->len -= start;
    }
    if (ps->len > MAX_LINE) {          /* 超长行：丢掉，别把内存吃满 */
        ps->len = 0;
        set_last("单行超过 64KB，已丢弃");
    }
}

/* 把当前已就绪的字节读干净（不阻塞：只读 PeekNamedPipe 报告的字节数） */
static int read_ready(Pipe *ps)
{
    int got = 0;
    for (;;) {
        DWORD avail = 0;
        if (!PeekNamedPipe(ps->h, NULL, 0, NULL, &avail, NULL)) {
            ps->eof = 1;
            return got;
        }
        if (avail == 0) return got;
        DWORD want = avail > 8192 ? 8192 : avail;
        char tmp[8192];
        DWORD n = 0;
        if (!ReadFile(ps->h, tmp, want, &n, NULL) || n == 0) {
            ps->eof = 1;
            return got;
        }
        EnterCriticalSection(&ps->lock);
        if (ps->len + n > ps->cap) {
            size_t ncap = ps->cap ? ps->cap : 4096;
            while (ncap < ps->len + n) ncap *= 2;
            if (ncap > MAX_BUF) ncap = MAX_BUF;
            char *nb = (char *)realloc(ps->buf, ncap);
            if (nb) { ps->buf = nb; ps->cap = ncap; }
        }
        if (ps->len + n <= ps->cap) {
            memcpy(ps->buf + ps->len, tmp, n);
            ps->len += n;
            drain_lines(ps);
        }
        got += (int)n;
        LeaveCriticalSection(&ps->lock);
    }
}

/* 管道名 → 全路径；已带 \\ 前缀的原样保留 */
static void build_path(const char *name, char *out, size_t cap)
{
    if (strncmp(name, "\\\\", 2) == 0) {
        strncpy(out, name, cap - 1);
        out[cap - 1] = '\0';
    } else {
        _snprintf(out, cap - 1, "\\\\.\\pipe\\%s", name);
        out[cap - 1] = '\0';
    }
}

/* 取一个空闲槽位；没有返回 -1 */
static int alloc_slot(void)
{
    int i;
    for (i = 0; i < MAX_PIPES; i++) {
        if (!g_pipes[i].used) return i;
    }
    return -1;
}

int impor_ipc_serve(const char *name, int timeout_ms)
{
    ensure_init();
    if (!name || !*name) {
        set_last("管道名不能为空");
        return -1;
    }
    char path[512];
    build_path(name, path, sizeof(path));

    int slot = alloc_slot();
    if (slot < 0) {
        set_last("管道连接数已满（最多 8 条）");
        return -1;
    }

    /* duplex、字节流、阻塞；缓冲区 64KB，单实例 */
    HANDLE h = CreateNamedPipeA(path,
                                PIPE_ACCESS_DUPLEX,
                                PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
                                1, 65536, 65536, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) {
        _snprintf(g_last, sizeof(g_last) - 1, "创建命名管道失败，错误码 %lu",
                  (unsigned long)GetLastError());
        g_last[sizeof(g_last) - 1] = '\0';
        return -1;
    }

    Pipe *ps = &g_pipes[slot];
    ZeroMemory(ps, sizeof(*ps));
    ps->used = 1;
    ps->role = 1;
    ps->h = h;
    InitializeCriticalSection(&ps->lock);
    set_last("");
    return slot + 1;
}

/* 等客户端连上来；返回 1 已连接，0 超时/对端没来，<0 错。阻塞握手，调用方应在连接就绪后调用 */
int impor_ipc_accept(int id, int timeout_ms)
{
    Pipe *ps = get_pipe(id);
    if (!ps) { set_last("无效的管道 id"); return -1; }
    if (!ConnectNamedPipe(ps->h, NULL)) {
        DWORD err = GetLastError();
        if (err != ERROR_PIPE_CONNECTED) {
            _snprintf(ps->err, sizeof(ps->err) - 1, "等待连接失败，错误码 %lu",
                      (unsigned long)err);
            ps->err[sizeof(ps->err) - 1] = '\0';
            set_last(ps->err);
            return 0;
        }
    }
    return 1;
}

int impor_ipc_open(const char *name, int timeout_ms)
{
    ensure_init();
    if (!name || !*name) {
        set_last("管道名不能为空");
        return -1;
    }
    char path[512];
    build_path(name, path, sizeof(path));

    int slot = alloc_slot();
    if (slot < 0) {
        set_last("管道连接数已满（最多 8 条）");
        return -1;
    }

    DWORD deadline = GetTickCount() + (DWORD)(timeout_ms > 0 ? timeout_ms : 0);
    HANDLE h = INVALID_HANDLE_VALUE;
    for (;;) {
        h = CreateFileA(path, GENERIC_READ | GENERIC_WRITE, 0, NULL,
                        OPEN_EXISTING, 0, NULL);
        if (h != INVALID_HANDLE_VALUE) break;
        DWORD err = GetLastError();
        if (err != ERROR_PIPE_BUSY && err != ERROR_FILE_NOT_FOUND) {
            _snprintf(g_last, sizeof(g_last) - 1, "连接管道失败，错误码 %lu", (unsigned long)err);
            g_last[sizeof(g_last) - 1] = '\0';
            return -1;
        }
        if (GetTickCount() >= deadline) {
            set_last(err == ERROR_PIPE_BUSY ? "管道忙，等待超时" : "管道不存在（宿主没启动？）");
            return -1;
        }
        DWORD left = deadline - GetTickCount();
        if (left > 200) left = 200;
        WaitNamedPipeA(path, left);
        Sleep(20);
    }

    /* 字节模式：保证按字节流读，不会因为消息边界被切成"半个中文" */
    DWORD mode = PIPE_READMODE_BYTE;
    SetNamedPipeHandleState(h, &mode, NULL, NULL);

    Pipe *ps = &g_pipes[slot];
    ZeroMemory(ps, sizeof(*ps));
    ps->used = 1;
    ps->role = 0;
    ps->h = h;
    InitializeCriticalSection(&ps->lock);
    set_last("");
    return slot + 1;
}

int impor_ipc_write(int id, const char *text)
{
    Pipe *ps = get_pipe(id);
    if (!ps) { set_last("无效的管道 id"); return -1; }
    if (!text) return 0;
    size_t total = strlen(text);
    size_t done = 0;
    while (done < total) {
        DWORD n = 0;
        if (!WriteFile(ps->h, text + done, (DWORD)(total - done), &n, NULL)) {
            _snprintf(ps->err, sizeof(ps->err) - 1, "写入失败，错误码 %lu", (unsigned long)GetLastError());
            ps->err[sizeof(ps->err) - 1] = '\0';
            set_last(ps->err);
            ps->eof = 1;
            return -1;
        }
        if (n == 0) break;
        done += n;
    }
    return (int)done;
}

int impor_ipc_write_line(int id, const char *text)
{
    int n = impor_ipc_write(id, text);
    if (n < 0) return n;
    int m = impor_ipc_write(id, "\n");
    if (m < 0) return m;
    return n + m;
}

int impor_ipc_poll(int id, int timeout_ms)
{
    Pipe *ps = get_pipe(id);
    if (!ps) { set_last("无效的管道 id"); return -1; }
    DWORD deadline = GetTickCount() + (DWORD)(timeout_ms > 0 ? timeout_ms : 0);
    for (;;) {
        EnterCriticalSection(&ps->lock);
        int n = ps->nlines;
        LeaveCriticalSection(&ps->lock);
        if (n > 0) return n;
        if (ps->eof) return -1;

        if (read_ready(ps) > 0) continue;

        EnterCriticalSection(&ps->lock);
        n = ps->nlines;
        LeaveCriticalSection(&ps->lock);
        if (n > 0) return n;
        if (ps->eof) return -1;

        if (GetTickCount() >= deadline) return 0;
        Sleep(1);
    }
}

const char *impor_ipc_line(int id)
{
    Pipe *ps = get_pipe(id);
    if (!ps) return "";
    EnterCriticalSection(&ps->lock);
    if (ps->nlines <= 0) {
        LeaveCriticalSection(&ps->lock);
        return "";
    }
    char *s = ps->lines[0];
    memmove(ps->lines, ps->lines + 1, (size_t)(ps->nlines - 1) * sizeof(char *));
    ps->nlines--;
    LeaveCriticalSection(&ps->lock);

    EnterCriticalSection(&g_line_lock);
    size_t n = strlen(s);
    if (n > MAX_LINE) n = MAX_LINE;
    memcpy(g_line, s, n);
    g_line[n] = '\0';
    LeaveCriticalSection(&g_line_lock);
    free(s);
    return g_line;
}

int impor_ipc_lines(int id)
{
    Pipe *ps = get_pipe(id);
    if (!ps) return -1;
    EnterCriticalSection(&ps->lock);
    int n = ps->nlines;
    LeaveCriticalSection(&ps->lock);
    return n;
}

int impor_ipc_closed(int id)
{
    Pipe *ps = get_pipe(id);
    if (!ps) return 1;
    return ps->eof ? 1 : 0;
}

int impor_ipc_close(int id)
{
    Pipe *ps = get_pipe(id);
    if (!ps) return 0;
    if (ps->h != INVALID_HANDLE_VALUE) {
        if (ps->role == 1) DisconnectNamedPipe(ps->h);
        CloseHandle(ps->h);
    }
    ps->h = INVALID_HANDLE_VALUE;
    EnterCriticalSection(&ps->lock);
    int i;
    for (i = 0; i < ps->nlines; i++) free(ps->lines[i]);
    free(ps->lines);
    ps->lines = NULL;
    ps->nlines = ps->cap_lines = 0;
    free(ps->buf);
    ps->buf = NULL;
    ps->len = ps->cap = 0;
    LeaveCriticalSection(&ps->lock);
    DeleteCriticalSection(&ps->lock);
    ps->used = 0;
    return 1;
}

/* 宿主退出后便于一次性清洗 */
int impor_ipc_close_all(void)
{
    int i, n = 0;
    for (i = 1; i <= MAX_PIPES; i++) {
        if (g_pipes[i - 1].used) {
            impor_ipc_close(i);
            n++;
        }
    }
    return n;
}
