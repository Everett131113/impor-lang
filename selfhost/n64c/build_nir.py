# -*- coding: utf-8 -*-
"""把 NaiveProgram 序列化成 .nir 文本（Impor codegen 的输入），并生成期望 PE。"""
import sys, os
t = r"C:\Users\41482\AppData\Local\Temp\n64c"
sys.path.insert(0, t)
from naive_ref import NaiveEmitter

OPCODE_TAG = {
    "label": "LB", "const": "CN", "load": "LD", "store": "ST", "binop": "BO",
    "unop": "UN", "jump": "JP", "jfalse": "JF", "call": "CL",
    "return": "RT", "print": "PR",
}

def serialize(program):
    lines = []
    for fn in program["funcs"]:
        h = ["FN", fn["name"]] + list(fn["params"])
        lines.append("~".join(h))
        for ins in fn["body"]:
            tag = OPCODE_TAG[ins[0]]
            if ins[0] == "const":
                _, dst, val = ins
                kind = "S" if isinstance(val, str) else "I"
                lines.append("~".join(["CN", dst, kind, str(val)]))
            else:
                lines.append("~".join([tag] + [str(x) for x in ins[1:]]))
        lines.append("EN")
    return "\n".join(lines) + "\n"

def make(name, program):
    nir = serialize(program)
    # newline="" 禁止 Windows 文本模式把 \n 转成 \r\n，
    # 否则 codegen fileread 后按 \n split 会残留 \r 污染字段。
    open(os.path.join(t, name + ".nir"), "w", encoding="utf-8",
         newline="").write(nir)
    pe = NaiveEmitter(program).emit()
    open(os.path.join(t, name + ".expected.exe"), "wb").write(pe)
    print(name, "nir lines", nir.count("\n"), "expected PE", len(pe))

if __name__ == "__main__":
    import test_naive as _tn  # noqa
