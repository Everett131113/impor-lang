# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.interpreter import parse_source

src = '''def esc_str(s) {
    var out = ""
    var i = 0
    while i < len(s) {
        var k = ord(strcut(s, i, i + 1))
        if k == 92 { set out = out + "\\b" }
        else if k == 126 { set out = out + "\\w" }
        else if k == 10 { set out = out + "\\n" }
        else if k == 9 { set out = out + "\\t" }
        else if k == 13 { set out = out + "\\r" }
        else { set out = out + strcut(s, i, i + 1) }
        set i = i + 1
    }
    return out
}
'''
try:
    parse_source(src, "t.impor")
    print("OK")
except Exception as e:
    print("ERR ->", e)
