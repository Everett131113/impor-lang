import pe_util, disx
for tag in ("g1","c1"):
    p=r"C:\impor_diag\h3_%s.exe"%tag
    d=open(p,"rb").read(); pe,opt,entry,b,sections=pe_util.parse(d)
    print("=====",tag,"entry 0x%x"%entry)
    for st in (0x1c20,):
        disx.dis(d, st, 30)
