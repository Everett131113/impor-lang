import pe_util, disx
for tag in ("gen1","c1"):
    p=r"C:\impor_diag\g1_%s.exe"%tag
    d=open(p,"rb").read()
    pe,opt,entry,b,sections=pe_util.parse(d)
    print("=====",tag,"entry rva 0x%x"%entry)
    # find .data
    # disassemble from 0x1000 up to 0x1200 enough to see start
    disx.dis(d, 0x1000, 70)
