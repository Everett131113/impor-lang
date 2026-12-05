import pe_util, disx
p = r"C:\impor_diag\h3_p.exe"
pe,opt,entry,base,secs = pe_util.parse(p)
print("entry rva", hex(entry), "secs", secs)
data = open(p,"rb").read()
tsec = [s for s in secs if s[0]==b".text" or s[0]==".text"][0]
print("text", tsec)
raw = tsec[2] if isinstance(tsec[2],int) else tsec[3]
# find code bytes for whole text
off = tsec[3]; rva = tsec[1]; size = tsec[4]
code = data[off:off+size]
disx.dis(code, rva, 60) if False else None
# disassemble around entry
start = entry - rva
disx.dis(code[start-0:start+120], entry, 40)
