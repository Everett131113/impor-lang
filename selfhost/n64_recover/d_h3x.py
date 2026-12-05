import pe_util, disx
def dump(p, n=40):
    data = open(p,"rb").read()
    pe,opt,entry,base,secs = pe_util.parse(data)
    t = [s for s in secs if (s[0]==".text" or s[0]==b".text")][0]
    off, rva, size = t[3], t[1], t[4]
    code = data[off:off+size]
    print("=== ", p, " entry=", hex(entry))
    st = entry - rva
    print(disx.dis(code[st:st+400], entry, n))
for f in [r"C:\impor_diag\h3_p.exe", r"C:\impor_diag\h3_g3.exe"]:
    try: dump(f)
    except Exception as e: print("ERR", f, e)
