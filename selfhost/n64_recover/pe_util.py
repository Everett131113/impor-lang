# -*- coding: utf-8 -*-
"""PE64 只读工具：节区、IAT、入口、字符串提取。"""
import struct
import sys


def u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def u64(b, o):
    return struct.unpack_from("<Q", b, o)[0]


def parse(data):
    pe = u32(data, 0x3C)
    nsec = u16(data, pe + 6)
    opt = pe + 24
    entry = u32(data, opt + 16)
    image_base = u64(data, opt + 24)
    sec_off = opt + u16(data, pe + 20)
    sections = []
    for i in range(nsec):
        b = sec_off + i * 40
        name = data[b:b + 8].rstrip(b"\x00").decode("latin-1")
        vsize, rva, raw_size, raw_ptr = u32(data, b + 8), u32(data, b + 12), u32(data, b + 16), u32(data, b + 20)
        sections.append((name, rva, vsize, raw_ptr, raw_size))
    return pe, opt, entry, image_base, sections


def rva_to_off(sections, rva):
    for name, srva, vsize, raw_ptr, raw_size in sections:
        if srva <= rva < srva + max(vsize, raw_size):
            return raw_ptr + (rva - srva)
    return None


def read_cstr(data, off):
    end = data.find(b"\x00", off)
    return data[off:end].decode("latin-1") if end >= 0 else data[off:].decode("latin-1")


def iat(data, opt, sections):
    dd = opt + 112
    imp_rva = u32(data, dd + 8)
    out = []
    if imp_rva == 0:
        return out
    iid = rva_to_off(sections, imp_rva)
    while True:
        ilt, tds, fwd, name_rva, iat_rva = struct.unpack_from("<IIIII", data, iid)
        if name_rva == 0 and ilt == 0:
            break
        dll = read_cstr(data, rva_to_off(sections, name_rva))
        funcs = []
        thunk = rva_to_off(sections, ilt)
        while True:
            val = u64(data, thunk)
            if val == 0:
                break
            if val & 0x8000000000000000:
                funcs.append("ord%d" % (val & 0xFFFF))
            else:
                funcs.append(read_cstr(data, rva_to_off(sections, val) + 2))
            thunk += 8
        out.append((dll, funcs))
        iid += 20
    return out


def ascii_strings(data, minlen=4):
    out = []
    cur = b""
    start = 0
    for i, ch in enumerate(data):
        if 32 <= ch < 127:
            if not cur:
                start = i
            cur += bytes([ch])
        else:
            if len(cur) >= minlen:
                out.append((start, cur.decode("latin-1")))
            cur = b""
    if len(cur) >= minlen:
        out.append((start, cur.decode("latin-1")))
    return out


if __name__ == "__main__":
    path = sys.argv[1]
    data = open(path, "rb").read()
    pe, opt, entry, base, sections = parse(data)
    print("entry rva", hex(entry), "imagebase", hex(base), "size", len(data))
    for s in sections:
        print("sec", s[0], "rva", hex(s[1]), "vsize", hex(s[2]), "raw", hex(s[3]), hex(s[4]))
    print("== IAT ==")
    for dll, funcs in iat(data, opt, sections):
        print(dll, funcs)
