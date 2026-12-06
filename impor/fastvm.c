/* Impor 快速循环虚拟机（第二轮加速：把热路径下沉到 C）
 *
 * 解释器把「纯算术计数循环」编译成一张线性指令表，整段交给这里执行：
 * 值全部待在本文件的 int64 寄存器数组里，一次 C 循环跑完 N 圈，
 * 中途不回到 Python，也不做任何字典查找。
 *
 * 语义与解释器严格一致：
 *   - 每条 + - * 都用 __builtin_*_overflow 检查，越界立刻停下，
 *     返回出错指令下标（Python 侧据此取该节点的行号/列号抛 E1012）；
 *   - 循环变量在寄存器里随圈推进，退出后等于「第一个越过界的值」，
 *     与 while 版本一致；
 *   - 出错时不写该指令的目的寄存器，反向写回后与树遍历的中间状态一致。
 *
 * 这份文件只在首次使用时由 gcc/tcc 编成 DLL 缓存起来，编不出来就静默回退
 * Python 路径，不影响任何功能。
 */

#include <stdint.h>
#include <stddef.h>

#ifdef _WIN32
#define VM_API __declspec(dllexport)
#else
#define VM_API
#endif

typedef struct {
    int32_t op;
    int32_t dst;
    int32_t s1;
    int32_t s2;
} vm_ins;

/* 操作码：只有这五种，够覆盖 x = a + b*2 这类形状 */
enum {
    VM_MOV_IMM = 0,   /* dst = imm[s1] */
    VM_MOV_REG = 1,   /* dst = reg[s1] */
    VM_ADD = 2,       /* dst = reg[s1] + reg[s2] */
    VM_SUB = 3,
    VM_MUL = 4
};

VM_API int fastvm_version(void) { return 1; }

/* 溢出检查：不用 __builtin_*_overflow（Dev-Cpp 自带的 GCC 4.x 没有），
 * 手写等价判断，任何 C99 编译器都能编。 */
static int add_ovf(int64_t a, int64_t b, int64_t *out)
{
    if ((b > 0 && a > INT64_MAX - b) || (b < 0 && a < INT64_MIN - b)) return 1;
    *out = a + b;
    return 0;
}

static int sub_ovf(int64_t a, int64_t b, int64_t *out)
{
    if ((b < 0 && a > INT64_MAX + b) || (b > 0 && a < INT64_MIN + b)) return 1;
    *out = a - b;
    return 0;
}

static int mul_ovf(int64_t a, int64_t b, int64_t *out)
{
    int64_t r;
    if (a == 0 || b == 0) { *out = 0; return 0; }
    if ((a == -1 && b == INT64_MIN) || (b == -1 && a == INT64_MIN)) return 1;
    r = (int64_t)((uint64_t)a * (uint64_t)b);
    if (r / b != a) return 1;
    *out = r;
    return 0;
}

/* 返回 0 表示跑完（*out_iters 写迭代次数）；
 * 返回 k+1 表示第 k 条指令溢出，*out_iters 写已完成的整圈数。 */
VM_API int fastvm_run(int64_t *regs, int32_t nregs,
                      const vm_ins *code, int32_t ncode,
                      const int64_t *imm, int32_t nimm,
                      int32_t lv, int64_t start, int64_t stop, int32_t step,
                      int64_t *out_iters)
{
    int64_t i = start;
    int64_t iters = 0;
    int64_t r, x, y;
    int32_t k;

    if (nregs <= 0 || lv < 0 || lv >= nregs) { *out_iters = 0; return 0; }
    (void)nimm;

    for (;;) {
        if (step > 0) { if (i >= stop) break; }
        else { if (i <= stop) break; }
        regs[lv] = i;
        for (k = 0; k < ncode; k++) {
            const vm_ins *in = &code[k];
            switch (in->op) {
            case VM_MOV_IMM:
                r = imm[in->s1];
                break;
            case VM_MOV_REG:
                r = regs[in->s1];
                break;
            case VM_ADD:
                x = regs[in->s1]; y = regs[in->s2];
                if (add_ovf(x, y, &r)) {
                    regs[lv] = i; *out_iters = iters; return k + 1;
                }
                break;
            case VM_SUB:
                x = regs[in->s1]; y = regs[in->s2];
                if (sub_ovf(x, y, &r)) {
                    regs[lv] = i; *out_iters = iters; return k + 1;
                }
                break;
            case VM_MUL:
                x = regs[in->s1]; y = regs[in->s2];
                if (mul_ovf(x, y, &r)) {
                    regs[lv] = i; *out_iters = iters; return k + 1;
                }
                break;
            default:
                break;
            }
            regs[in->dst] = r;
        }
        iters++;
        i += (step > 0 ? 1 : -1);
    }
    regs[lv] = i;
    *out_iters = iters;
    return 0;
}