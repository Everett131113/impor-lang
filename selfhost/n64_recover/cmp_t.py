import sys
p1=r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_c1.exe"
p2=r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_c2.exe"
import pe_util
def tex(p):
    d=open(p,"rb").read()
    pe,opt,entry,b,sections=pe_util.parse(d)
    for s in sections:
        if s[0]==".text":
            raw_ptr=s[3]; raw_size=s[4]
            return d[raw_ptr:raw_ptr+raw_size]
    return b""
t1=tex(p1); t2=tex(p2)
print("text len", len(t1), len(t2))
pat=bytes.fromhex("554889e55657488 3ec30488 94df8".replace(" ",""))
print("pattern len", len(pat))
i1=t1.find(pat); i2=t2.find(pat)
print("rt_strcut prologue at file-text off c1=0x%x c2=0x%x"%(i1,i2))
# first divergence
n=min(len(t1),len(t2))
for i in range(n):
    if t1[i]!=t2[i]:
        print("first diff at 0x%x"%i); break
else:
    print("no diff within common prefix")
# count diff runs
diffs=0; runs=0; inrun=False
for i in range(n):
    if t1[i]!=t2[i]:
        diffs+=1
        if not inrun: runs+=1; inrun=True
    else:
        inrun=False
print("diff bytes", diffs, "runs", runs)
