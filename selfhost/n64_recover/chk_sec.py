import sys, os
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_recover")
import pe_util
data = open(r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe","rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)
print("entry", hex(entry))
for name, rva, vsize, raw_ptr, raw_size in sections:
    print("sec", name, "rva", hex(rva), "vsize", hex(vsize), "raw", hex(raw_ptr), hex(raw_size))
off = pe_util.rva_to_off(sections, 0x1356)
print("file off of 0x1356:", hex(off) if off else None)
print("bytes at 0x1356:", data[off:off+16].hex() if off else None)