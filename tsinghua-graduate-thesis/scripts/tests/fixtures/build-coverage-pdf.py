"""Reproduce scan-and-blank.pdf. Synthetic bars, no text, user files or fonts."""
import sys
from pathlib import Path


def build(pages=2, letter_last=False, *, letter_pages=(), blank_pages=None):
    kids = " ".join(f"{i + 6} 0 R" for i in range(pages))
    # By default, alternate image and white pages for the renderer regression.
    raster = "".join("\x00" if 3 <= x <= 12 and y % 3 == 1 else "\xff"
                     for y in range(32) for x in range(16))
    draw = "q 450 0 0 600 65 120 cm /Scan Do Q\n"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {pages} /Kids [{kids}] >>",
        "<< /Type /XObject /Subtype /Image /Width 16 /Height 32 /ColorSpace /DeviceGray "
        f"/BitsPerComponent 8 /Length {len(raster)} >>\nstream\n{raster}\nendstream",
        f"<< /Length {len(draw)} >>\nstream\n{draw}endstream",
        "<< /Length 0 >>\nstream\nendstream",
    ]
    for number in range(1, pages + 1):
        letter = number in letter_pages or (letter_last and number == pages)
        box = "612 792" if letter else "595.28 841.89"
        blank = number in blank_pages if blank_pages is not None else number % 2 == 0
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {box}] "
                       f"/Resources << /XObject << /Scan 3 0 R >> >> /Contents {5 if blank else 4} 0 R >>")
    pdf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = ["0000000000 65535 f "]
    for i, obj in enumerate(objects, 1):
        offsets.append(f"{len(pdf):010d} 00000 n ")
        pdf.extend(f"{i} 0 obj\n{obj}\nendobj\n".encode("latin1"))
    xref = len(pdf)
    pdf.extend((f"xref\n0 {len(offsets)}\n" + "\n".join(offsets) +
                f"\ntrailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode())
    return pdf


if __name__ == "__main__":
    if len(sys.argv) == 2:
        Path(sys.argv[1]).write_bytes(build(501, letter_last=True))
    else:
        Path(__file__).with_name("scan-and-blank.pdf").write_bytes(build())
