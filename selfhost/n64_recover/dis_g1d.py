import pe_util, disx
for tag,st in (("gen1",0x1c30),("c1",0x1c30)):
    p=r"C:\impor_diag\g1_%s.exe"%tag
    d=open(p,"rb").read()
    print("=====",tag)
    disx.dis(d, st, 22)
    pe,opt,entry,b,sections=pe_util.parse(d)
    for s in sections: print("  sec",s)
