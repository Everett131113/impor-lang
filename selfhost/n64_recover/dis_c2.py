import pe_util, disx
p=r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_c2.exe"
d=open(p,"rb").read()
for st,n in ((0x1cd20,60),(0x1cd60,40),(0x1e830,60),(0x255b0,40)):
    print("=== 0x%x"%st)
    disx.dis(d, st, n)
