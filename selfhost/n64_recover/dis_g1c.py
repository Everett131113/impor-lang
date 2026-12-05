import pe_util, disx
p=r"C:\impor_diag\g1_c1.exe"
d=open(p,"rb").read()
pe,opt,entry,b,sections=pe_util.parse(d)
print("entry",hex(entry))
disx.dis(d, entry-0x60, 45)
