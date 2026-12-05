import pe_util, disx
for tag in ("g1","c1"):
    p=r"C:\impor_diag\h3_%s.exe"%tag
    d=open(p,"rb").read(); pe,opt,entry,b,sections=pe_util.parse(d)
    print("=====",tag,"entry 0x%x"%entry)
    disx.dis(d, entry-0x30, 26)
