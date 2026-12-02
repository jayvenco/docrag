"""Create small demo documents (md, csv, docx, pdf, png) for tests, e2e runs and screenshots."""

import sys
from pathlib import Path

import docx

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "demo-docs")
OUT.mkdir(parents=True, exist_ok=True)

(OUT / "handbook.md").write_text("""# Employee Handbook 2026

## Leave policy
Employees receive 26 days of paid annual leave per year. Unused leave can be carried over until 31 March of the
following year.

## Notice period
The notice period for permanent contracts is two months for the employee and three months for the employer.

## Remote work
Remote work is allowed up to three days per week after approval by the team lead.
""")
(OUT / "equipment.csv").write_text("item,owner,purchase_date,price_eur\nLaptop X1,Anna,2026-01-12,1450\n"
                                   "Monitor 27in,Bram,2026-02-03,320\nDocking station,Anna,2026-02-10,210\n"
                                   "Headset,Chris,2026-03-01,89\n")
d = docx.Document()
d.add_heading("Supplier contract", 1)
d.add_paragraph("The supplier Acme BV delivers office furniture. Payment term is 30 days after invoice date. "
                "The contract runs until 1 June 2027 and renews automatically for one year.")
t = d.add_table(rows=2, cols=2)
t.cell(0, 0).text, t.cell(0, 1).text = "Penalty", "5% per week of delay"
t.cell(1, 0).text, t.cell(1, 1).text = "Contact", "j.devries@acme.example"
d.save(OUT / "contract.docx")

content = (b"BT /F1 14 Tf 72 720 Td (Safety manual: the fire assembly point is the north parking lot.) Tj "
           b"0 -24 Td (Evacuation drills take place every first Monday of April and October.) Tj ET")
objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
pdf, offsets = b"%PDF-1.4\n", []
for i, o in enumerate(objs, 1):
    offsets.append(len(pdf))
    pdf += b"%d 0 obj\n" % i + o + b"\nendobj\n"
xref = len(pdf)
pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
pdf += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
(OUT / "safety.pdf").write_bytes(pdf)

try:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(channel=sys.argv[2] if len(sys.argv) > 2 else None)
        pg = b.new_page(viewport={"width": 700, "height": 260})
        pg.set_content("<body style='font:28px Arial;padding:30px;background:#fff'><b>Whiteboard notes</b><br>"
                       "Server room door code changes on 15 December.<br>Ask Dana for the new badge.</body>")
        pg.screenshot(path=str(OUT / "whiteboard.png"))
        b.close()
except Exception as exc:  # playwright optional
    print("skipped whiteboard.png:", exc)
print("demo documents in", OUT)
