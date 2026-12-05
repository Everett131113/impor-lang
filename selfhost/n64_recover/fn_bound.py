import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_recover")
import pe_util
gen2 = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe"
data = open(gen2,"rb").read()
pe, opt, entry, base0, sections = pe_util.parse(data)
name0, rva0, vsize, raw_ptr, raw_size = sections[0]
base_off = pe_util.rva_to_off(sections, rva0)
text = data[base_off:base_off+vsize]
# 找 push rbp; mov rbp,rsp = 55 48 89 E5
prologues = []
idx = 0
pat = b"\x55\x48\x89\xe5"
while True:
    j = text.find(pat, idx)
    if j < 0: break
    prologues.append(rva0 + j)
    idx = j + 1
# 找包含 0x1cbaf 的函数
starts = [p for p in prologues if p <= 0x1cbaf]
fn_start = starts[-1]
after = [p for p in prologues if p > 0x1cbaf]
fn_end = after[0] if after else rva0+vsize
print("function containing crash: start", hex(fn_start), "end", hex(fn_end))