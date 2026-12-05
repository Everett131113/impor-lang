import pe_util, disx
for tag,st in (("gen1",0x1c60),("c1",0x1c60)):
    p=r"C:\impor_diag\g1_%s.exe"%tag
    d=open(p,"rb").read()
    print("=====",tag)
    disx.dis(d, st, 60)
