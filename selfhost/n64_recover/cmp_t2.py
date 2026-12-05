import pe_util, capstone
p1=r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_c1.exe"
p2=r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_c2.exe"
def tex(p):
    d=open(p,"rb").read(); pe,opt,entry,b,sections=pe_util.parse(d)
    for s in sections:
        if s[0]==".text": return d[s[3]:s[3]+s[4]]
t1=tex(p1); t2=tex(p2)
print("c1 head ", t1[:0x60].hex())
print("c2 head ", t2[:0x60].hex())
# alignment search: find shift after which they match for a long run
def find_shift(t1,t2,start):
    for sh in range(0,0x1000):
        if t1[start:start+64] == t2[start+sh:start+sh+64]:
            return sh
    return None
for st in (0x40,0x100,0x400,0x800,0x1000):
    print("shift at 0x%x ->"%st, find_shift(t1,t2,st))
