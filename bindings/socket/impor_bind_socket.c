/* Impor 绑定：TCP 套接字服务端 + 客户端（v5.10.0）
 *
 * 为什么要有这一层：
 *   Impor 的 ffi_call 只做「函数调用 → 返回值」，参数只能 int/bool/float/cstr/ptr/addr，
 *   返回只能 int/float/bool/cstr/void/ptr，而且没有「阻塞等连接」「往缓冲区里读出参」
 *   这类能力。Winsock 的 listen/accept/recv 全是这种形状，直接 ffi 调不了。
 *   所以这里用一个薄 C 层把句柄压成小整数，把读到的字节按 UTF-8 文本返回，
 *   Impor 侧只看到 int / cstr 两种类型 —— 和 http / sqlite3 绑定同一个套路。
 *
 * 编译（64 位，必须和 impor run 的解释器位宽一致）：
 *   gcc -shared -O2 -o impor_bind_socket.dll impor_bind_socket.c -lws2_32
 *
 * 导出：
 *   int  impor_socket_init()                              启动 Winsock（幂等），1/0
 *   int  impor_socket_listen(cstr host, int port)         监听，返回服务端句柄 1..8
 *   int  impor_socket_port(int srv)                       实际端口（port=0 时由系统分配）
 *   int  impor_socket_accept(int srv, int timeout_ms)     等连接：>0 连接句柄 / 0 超时 / -1 错
 *   int  impor_socket_wait(int conn, int timeout_ms)      是否有数据可读：1/0/-1
 *   cstr impor_socket_recv(int conn, int max_bytes)       读一段（对端关闭返回空串）
 *   int  impor_socket_last_len(int conn)                  上一次 recv 交付的字节数
 *   int  impor_socket_closed(int conn)                    对端是否已关闭：1/0
 *   int  impor_socket_send(int conn, cstr data)           写一段，返回字节数 / -1
 *   int  impor_socket_close(int conn)                     关闭连接，1/0
 *   int  impor_socket_close_server(int srv)               关闭监听，1/0
 *   int  impor_socket_nodelay(int conn)                   关 Nagle，1/0
 *   cstr impor_socket_peer(int conn)                      "ip:port"
 *   cstr impor_socket_last_error()                        最近一次错误文本
 *   int  impor_socket_count()                             当前占用的连接句柄数
 *   int  impor_socket_bytelen(cstr s)                     UTF-8 字节长度（HTTP 用）
 *
 * 边界（写清楚，不装没这回事）：
 *   - 传输按 UTF-8 文本处理。Impor 的字符串装不下 NUL 字节，所以**二进制响应**
 *     （图片/压缩包）发不出去，服务端只服务文本协议。收也一样：NUL 之后的内容会丢。
 *   - 单进程最多 8 个监听、64 条并发连接，超了明确报错而不是静默截断。
 *   - 每个连接一块读缓冲，recv 返回的指针在下一次对同一连接 recv 前有效；
 *     要长期保存就自己拷到 Impor 的字符串里（默认就是拷贝，所以正常用法没问题）。
 */
#define _WIN32_WINNT 0x0600   /* inet_ntop 需要 Vista+ 头声明，避免 -Wall 隐式声明警告 */
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_SRV 8
#define MAX_CONN 64
#define RECV_CAP (256 * 1024)   /* 单次 recv 上限，也决定每连接缓冲上限 */
#define RECV_DEF (64 * 1024)    /* 默认单次读 64 KB */

typedef struct {
    int used;
    SOCKET s;
    int port;
} Srv;

typedef struct {
    int used;
    int srv;
    SOCKET s;
    char *buf;
    int cap;
    /* 上一次 recv 末尾没凑满一个 UTF-8 字符的残字节，留到下一次拼上。
     * 不这么做的话，中文字符正好被 TCP 分块切断时会变成 U+FFFD，请求体永久损坏。 */
    unsigned char carry[8];
    int carry_len;
    int last_len;              /* 上一次 recv 实际交付给 Impor 的字节数 */
    int closed;                /* 对端已关闭 / 读错误 */
} Conn;

static Srv g_srv[MAX_SRV];
static Conn g_conn[MAX_CONN];
static CRITICAL_SECTION g_lock;
static volatile LONG g_lock_state = 0;   /* 0 未初始化 / 1 初始化中 / 2 就绪 */
static volatile LONG g_wsa = 0;
static char g_last[512];

static void ensure_lock(void)
{
    LONG st = InterlockedCompareExchange(&g_lock_state, 1, 0);
    if (st == 0) {
        InitializeCriticalSection(&g_lock);
        InterlockedExchange(&g_lock_state, 2);
    } else {
        while (InterlockedCompareExchange(&g_lock_state, 2, 2) != 2)
            Sleep(0);
    }
}

static void set_last(const char *msg, int code)
{
    if (!msg) msg = "";
    if (code) {
        _snprintf(g_last, sizeof(g_last) - 1, "%s（Winsock/系统错误 %d）", msg, code);
    } else {
        _snprintf(g_last, sizeof(g_last) - 1, "%s", msg);
    }
    g_last[sizeof(g_last) - 1] = '\0';
}

const char *impor_socket_last_error(void)
{
    return g_last;
}

int impor_socket_init(void)
{
    WSADATA wsa;
    ensure_lock();
    if (InterlockedCompareExchange(&g_wsa, 1, 0) == 0) {
        if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
            InterlockedExchange(&g_wsa, 0);
            set_last("WSAStartup 失败", WSAGetLastError());
            return 0;
        }
    }
    return 1;
}

/* ---------- 句柄表 ---------- */

static int alloc_srv(SOCKET s, int port)
{
    int i, id = 0;
    EnterCriticalSection(&g_lock);
    for (i = 0; i < MAX_SRV; i++) {
        if (!g_srv[i].used) {
            g_srv[i].used = 1;
            g_srv[i].s = s;
            g_srv[i].port = port;
            id = i + 1;
            break;
        }
    }
    LeaveCriticalSection(&g_lock);
    return id;
}

static Srv *get_srv(int id)
{
    if (id < 1 || id > MAX_SRV || !g_srv[id - 1].used) return NULL;
    return &g_srv[id - 1];
}

static int alloc_conn(SOCKET s, int srv)
{
    int i, id = 0;
    EnterCriticalSection(&g_lock);
    for (i = 0; i < MAX_CONN; i++) {
        if (!g_conn[i].used) {
            g_conn[i].used = 1;
            g_conn[i].srv = srv;
            g_conn[i].s = s;
            g_conn[i].buf = NULL;
            g_conn[i].cap = 0;
            g_conn[i].carry_len = 0;
            g_conn[i].last_len = 0;
            id = i + 1;
            break;
        }
    }
    LeaveCriticalSection(&g_lock);
    if (id == 0) set_last("并发连接已达上限 64", 0);
    return id;
}

static Conn *get_conn(int id)
{
    if (id < 1 || id > MAX_CONN || !g_conn[id - 1].used) return NULL;
    return &g_conn[id - 1];
}

/* ---------- 监听 / 接受 ---------- */

int impor_socket_listen(const char *host, int port)
{
    SOCKET s;
    struct sockaddr_in addr;
    const char *bind_ip = "0.0.0.0";
    int id, opt = 1;
    unsigned long nonblock = 1;

    if (!impor_socket_init()) return 0;
    if (host && host[0] && strcmp(host, "localhost") != 0) bind_ip = host;
    if (host && strcmp(host, "localhost") == 0) bind_ip = "127.0.0.1";
    if (port < 0 || port > 65535) {
        set_last("端口必须在 0..65535", 0);
        return 0;
    }

    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((unsigned short)port);
    if (strcmp(bind_ip, "0.0.0.0") == 0) {
        addr.sin_addr.s_addr = htonl(INADDR_ANY);
    } else {
        unsigned long a = inet_addr(bind_ip);
        if (a == INADDR_NONE) {
            set_last("只支持 IPv4 地址（或 0.0.0.0 / localhost）", 0);
            return 0;
        }
        addr.sin_addr.s_addr = a;
    }

    s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) {
        set_last("socket 创建失败", WSAGetLastError());
        return 0;
    }
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, (const char *)&opt, sizeof(opt));
    if (bind(s, (struct sockaddr *)&addr, sizeof(addr)) == SOCKET_ERROR) {
        set_last("bind 失败（端口被占用？）", WSAGetLastError());
        closesocket(s);
        return 0;
    }
    if (listen(s, SOMAXCONN) == SOCKET_ERROR) {
        set_last("listen 失败", WSAGetLastError());
        closesocket(s);
        return 0;
    }
    /* 非阻塞 + select 等待，这样 accept 可以带超时，也不会把整个进程粘住 */
    ioctlsocket(s, FIONBIO, &nonblock);

    id = alloc_srv(s, port);
    if (id == 0) {
        closesocket(s);
        set_last("监听句柄已达上限 8", 0);
        return 0;
    }
    {
        struct sockaddr_in got;
        int glen = sizeof(got);
        if (getsockname(s, (struct sockaddr *)&got, &glen) == 0) {
            g_srv[id - 1].port = (int)ntohs(got.sin_port);
        }
    }
    return id;
}

int impor_socket_port(int srv)
{
    Srv *p = get_srv(srv);
    return p ? p->port : 0;
}

int impor_socket_accept(int srv, int timeout_ms)
{
    Srv *p = get_srv(srv);
    fd_set rd;
    struct timeval tv;
    int rc, id;
    SOCKET c;

    if (!p) {
        set_last("未知的监听句柄", 0);
        return -1;
    }
    FD_ZERO(&rd);
    FD_SET(p->s, &rd);
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;
    rc = select(0, &rd, NULL, NULL, &tv);
    if (rc == 0) return 0;                       /* 超时：正常的返回，不是错误 */
    if (rc == SOCKET_ERROR) {
        set_last("select 失败", WSAGetLastError());
        return -1;
    }
    c = accept(p->s, NULL, NULL);
    if (c == INVALID_SOCKET) {
        int e = WSAGetLastError();
        if (e == WSAEWOULDBLOCK) return 0;
        set_last("accept 失败", e);
        return -1;
    }
    /* 监听口是非阻塞的（要带超时），accept 出来的连接**显式设回阻塞**：
     * 服务端处理是「select 等可读 → recv」，用阻塞 recv 才不会空转。 */
    {
        unsigned long zero = 0;
        ioctlsocket(c, FIONBIO, &zero);
    }
    id = alloc_conn(c, srv);
    if (id == 0) {
        closesocket(c);
        return -1;
    }
    return id;
}

int impor_socket_close_server(int srv)
{
    Srv *p = get_srv(srv);
    if (!p) return 0;
    EnterCriticalSection(&g_lock);
    p->used = 0;
    closesocket(p->s);
    p->s = INVALID_SOCKET;
    LeaveCriticalSection(&g_lock);
    return 1;
}

/* ---------- 读 / 写 ---------- */

int impor_socket_wait(int conn, int timeout_ms)
{
    Conn *c = get_conn(conn);
    fd_set rd;
    struct timeval tv;
    int rc;
    if (!c) {
        set_last("未知的连接句柄", 0);
        return -1;
    }
    FD_ZERO(&rd);
    FD_SET(c->s, &rd);
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;
    rc = select(0, &rd, NULL, NULL, &tv);
    if (rc == 0) return 0;
    if (rc == SOCKET_ERROR) {
        set_last("select 失败", WSAGetLastError());
        return -1;
    }
    return 1;
}

/* 返回 p[0..n) 里「最后一个完整 UTF-8 字符之后」的字节边界。 */
static int utf8_prefix_len(const unsigned char *p, int n)
{
    int i = 0, last = 0;
    while (i < n) {
        unsigned char c = p[i];
        int need, k, ok = 1;
        if (c < 0x80) need = 0;
        else if ((c & 0xE0) == 0xC0) need = 1;
        else if ((c & 0xF0) == 0xE0) need = 2;
        else if ((c & 0xF8) == 0xF0) need = 3;
        else { i += 1; last = i; continue; }     /* 非法起始字节：原样放过，别卡死 */
        if (i + 1 + need > n) break;             /* 尾巴不完整：留给下一次 */
        for (k = 1; k <= need; k++) {
            if ((p[i + k] & 0xC0) != 0x80) { ok = 0; break; }
        }
        if (!ok) { i += 1; last = i; continue; }
        i += 1 + need;
        last = i;
    }
    return last;
}

const char *impor_socket_recv(int conn, int max_bytes)
{
    static const char empty[] = "";
    Conn *c = get_conn(conn);
    int want, got, total, full;

    if (!c) {
        set_last("未知的连接句柄", 0);
        return empty;
    }
    want = max_bytes > 0 ? max_bytes : RECV_DEF;
    if (want > RECV_CAP) want = RECV_CAP;
    if (c->cap < c->carry_len + want + 1) {
        char *nb = (char *)realloc(c->buf, (size_t)(c->carry_len + want + 1));
        if (!nb) {
            set_last("recv 缓冲分配失败", 0);
            return empty;
        }
        c->buf = nb;
        c->cap = c->carry_len + want + 1;
    }
    if (c->carry_len) memcpy(c->buf, c->carry, (size_t)c->carry_len);

    got = recv(c->s, c->buf + c->carry_len, want, 0);
    if (got == 0) {
        /* 对端关闭：把没凑满的残字节原样交付，不丢数据 */
        total = c->carry_len;
        c->carry_len = 0;
        c->buf[total] = '\0';
        c->last_len = total;
        c->closed = 1;
        return c->buf;
    }
    if (got < 0) {
        if (WSAGetLastError() == WSAEWOULDBLOCK) {
            c->buf[0] = '\0';
            c->last_len = 0;
            return c->buf;
        }
        set_last("recv 失败", WSAGetLastError());
        c->closed = 1;
        c->buf[0] = '\0';
        c->last_len = 0;
        return c->buf;
    }

    total = c->carry_len + got;
    full = utf8_prefix_len((const unsigned char *)c->buf, total);
    c->carry_len = total - full;
    if (c->carry_len) memcpy(c->carry, c->buf + full, (size_t)c->carry_len);
    c->buf[full] = '\0';
    c->last_len = full;
    return c->buf;
}

/* 上一次 impor_socket_recv 实际交付的字节数（= 完整字符的 UTF-8 字节数）。
 * HTTP 的 Content-Length 是按字节算的，Impor 的 len() 是按字符算的，
 * 靠这个数才能把「还要读多少字节」算准。 */
int impor_socket_last_len(int conn)
{
    Conn *c = get_conn(conn);
    return c ? c->last_len : 0;
}

/* 对端是否已关闭 / 读错误终止。recv 返回空串时用它区分「暂时没数据」和「连接没了」。 */
int impor_socket_closed(int conn)
{
    Conn *c = get_conn(conn);
    return c ? c->closed : 1;
}

int impor_socket_send(int conn, const char *data)
{
    Conn *c = get_conn(conn);
    int total = 0, n;
    if (!c) {
        set_last("未知的连接句柄", 0);
        return -1;
    }
    if (!data || !data[0]) return 0;
    n = (int)strlen(data);
    while (total < n) {
        int rc = send(c->s, data + total, n - total, 0);
        if (rc == SOCKET_ERROR) {
            set_last("send 失败", WSAGetLastError());
            return total > 0 ? total : -1;
        }
        total += rc;
    }
    return total;
}

int impor_socket_close(int conn)
{
    Conn *c = get_conn(conn);
    if (!c) return 0;
    EnterCriticalSection(&g_lock);
    c->used = 0;
    closesocket(c->s);
    c->s = INVALID_SOCKET;
    if (c->buf) {
        free(c->buf);
        c->buf = NULL;
    }
    c->cap = 0;
    c->carry_len = 0;
    c->last_len = 0;
    c->closed = 0;
    LeaveCriticalSection(&g_lock);
    return 1;
}

int impor_socket_nodelay(int conn)
{
    Conn *c = get_conn(conn);
    int opt = 1;
    if (!c) return 0;
    return setsockopt(c->s, IPPROTO_TCP, TCP_NODELAY,
                      (const char *)&opt, sizeof(opt)) == 0;
}

const char *impor_socket_peer(int conn)
{
    static char out[64];
    Conn *c = get_conn(conn);
    struct sockaddr_in a;
    int alen = sizeof(a);
    if (!c) return "";
    out[0] = '\0';
    if (getpeername(c->s, (struct sockaddr *)&a, &alen) == 0) {
        char ip[32];
        ip[0] = '\0';
        inet_ntop(AF_INET, &a.sin_addr, ip, sizeof(ip));
        _snprintf(out, sizeof(out) - 1, "%s:%d", ip, (int)ntohs(a.sin_port));
        out[sizeof(out) - 1] = '\0';
    }
    return out;
}

int impor_socket_count(void)
{
    int i, n = 0;
    EnterCriticalSection(&g_lock);
    for (i = 0; i < MAX_CONN; i++)
        if (g_conn[i].used) n++;
    LeaveCriticalSection(&g_lock);
    return n;
}

/* UTF-8 字符串的字节长度。HTTP 的 Content-Length 按字节算，Impor 的 len() 按字符算，
 * 在 C 这边数一遍是 O(n)，比在语言层逐字符 ord() 快两个数量级。 */
int impor_socket_bytelen(const char *s)
{
    return s ? (int)strlen(s) : 0;
}
