import pe_util, disx
for f in [r"C:\impor_diag\h3_p.exe", r"C:\impor_diag\h3_g3.exe"]:
    data = open(f,"rb").read()
    pe,opt,entry,base,secs = pe_util.parse(data)
    print("=== ", f, "entry", hex(entry), "base", hex(base), "image", hex(opt) if isinstance(opt,int) else "")
    disx.dis(data, entry, 45, stop_at_ret=True)
