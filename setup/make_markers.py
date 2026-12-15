"""Printable floor markers M1-M12: one numbered ArUco (4x4_50) square per A4 page, 16.9 cm black square.

Usage: python setup/make_markers.py Namma_markers_M1-M12_A4.pdf   Print at 100% scale, not fit to page.
"""
import argparse

import cv2
from PIL import Image, ImageDraw, ImageFont

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("output", help="output PDF path")
out = parser.parse_args().output
d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
W, H, side = 2480, 3508, 2000  # A4 at 300 dpi; marker 2000 px = 16.9 cm
font = ImageFont.load_default(size=220)
small = ImageFont.load_default(size=70)
pages = []
for i in range(1, 13):
    m = cv2.aruco.generateImageMarker(d, i, side, borderBits=1)
    page = Image.new("L", (W, H), 255)
    page.paste(Image.fromarray(m), ((W - side) // 2, 420))
    dr = ImageDraw.Draw(page)
    dr.text((W // 2, 2700), f"M{i}", font=font, fill=0, anchor="mm")
    dr.text((W // 2, 3050), "Tape flat to the floor. Do not fold.", font=small, fill=0, anchor="mm")
    dr.text((W // 2, 3170), "Print at 100%. Check the black square is 16.9 cm.", font=small, fill=0, anchor="mm")
    pages.append(page)
pages[0].save(out, format="PDF", save_all=True, append_images=pages[1:], resolution=300)
print(f"Wrote {len(pages)} A4 markers to {out}")
