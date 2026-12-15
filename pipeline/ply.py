"""Read and write the binary PLY files of trained Gaussians (one "vertex" element, numeric fields).

Our own few lines instead of the plyfile package, which is GPL. Reads binary little- or big-endian
and ASCII files with scalar properties (no lists), which covers every splat .ply we meet; writes
binary little-endian.

    v = read_vertices("point_cloud.ply")        # numpy structured array, v["x"], v["opacity"], ...
    write_vertices("out.ply", v[keep])
"""
from pathlib import Path

import numpy as np

TYPES = {"char": "i1", "int8": "i1", "uchar": "u1", "uint8": "u1", "short": "i2", "int16": "i2",
         "ushort": "u2", "uint16": "u2", "int": "i4", "int32": "i4", "uint": "u4", "uint32": "u4",
         "float": "f4", "float32": "f4", "double": "f8", "float64": "f8"}
NAMES = {"i1": "char", "u1": "uchar", "i2": "short", "u2": "ushort", "i4": "int", "u4": "uint",
         "f4": "float", "f8": "double"}


def read_vertices(path):
    """The "vertex" element of a PLY file as a numpy structured array."""
    with open(path, "rb") as f:
        if f.readline().strip() != b"ply":
            raise ValueError(f"{path} is not a PLY file")
        fmt, elements = None, []   # elements: [name, count, [(prop, dtype)]]
        while True:
            line = f.readline()
            if not line:
                raise ValueError(f"{path}: header has no end_header")
            word = line.split()
            if not word or word[0] in (b"comment", b"obj_info"):
                continue
            if word[0] == b"format":
                fmt = word[1].decode()
            elif word[0] == b"element":
                elements.append([word[1].decode(), int(word[2]), []])
            elif word[0] == b"property":
                if word[1] == b"list":
                    raise ValueError(f"{path}: list properties are not supported")
                elements[-1][2].append((word[2].decode(), TYPES[word[1].decode()]))
            elif word[0] == b"end_header":
                break
        if fmt not in ("binary_little_endian", "binary_big_endian", "ascii"):
            raise ValueError(f"{path}: unknown PLY format {fmt}")
        end = "<" if fmt == "binary_little_endian" else ">"
        for name, count, props in elements:
            dtype = np.dtype([(p, end + t) for p, t in props])
            if fmt == "ascii":
                rows = [f.readline().split() for _ in range(count)]
                data = np.array([tuple(r) for r in rows], dtype=np.dtype([(p, t) for p, t in props]))
            else:
                data = np.frombuffer(f.read(dtype.itemsize * count), dtype=dtype, count=count)
            if name == "vertex":
                return data.astype(dtype.newbyteorder("<")) if end == ">" else data
    raise ValueError(f"{path} has no vertex element")


def write_vertices(path, data):
    """Write a numpy structured array as the "vertex" element of a binary little-endian PLY."""
    data = np.ascontiguousarray(data)
    fields = []
    for name in data.dtype.names:
        t = data.dtype[name]
        fields.append((name, "<" + t.kind + str(t.itemsize)))
    data = data.astype(fields)
    header = ["ply", "format binary_little_endian 1.0", f"element vertex {len(data)}"]
    header += [f"property {NAMES[t[1:]]} {name}" for name, t in fields]
    header.append("end_header")
    with open(Path(path), "wb") as f:
        f.write(("\n".join(header) + "\n").encode("ascii"))
        f.write(data.tobytes())
