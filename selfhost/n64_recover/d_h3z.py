import pe_util, disx
for f in [r"C:\impor_diag\h3_p.exe", r"C:\impor_diag\h3_g3.exe"]:
    data = open(f,"rb").read()
    pe,opt,entry,base,secs = pe_util.parse(data)
    print("=== ", f)
    for s in secs: print("   sec", s[0], "rva", hex(s[1]), "vsize", hex(s[2]), "off", hex(s[3]), "rsize", hex(s[4]))
    disx.dis(data, 0x1c4d, 30)
    d = [s for s in secs if (s[0]==".data" or s[0]==b".data")]
    if d:
        s = d[0]
        print("   .data raw:", data[s[3]:s[3]+min(64,s[4])].hex())
