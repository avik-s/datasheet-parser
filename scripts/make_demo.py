"""Create small synthetic datasheets for a local Datasheet Parser demonstration."""
from pathlib import Path
import pymupdf

ROOT = Path(__file__).resolve().parents[1] / "examples" / "demo"
CONTENT = {
    "motor": ["Demo motor M24", "Rated voltage: 24 V", "Rated current: 2 A",
              "Rated speed: 3000 rpm", "Rated torque: 0.5 Nm",
              "Operating temperature: -20°C to 60°C"],
    "actuator": ["Demo actuator A12", "Rated voltage: 12 V", "Rated current: 1 A",
                 "Rated force: 100 N", "Stroke: 50 mm",
                 "Operating temperature: -10°C to 50°C"],
    "sensor": ["Demo sensor S5", "Rated voltage: 5 V", "Frequency: 50 Hz",
               "Pressure range: 0 to 100 kPa", "Operating temperature: -10°C to 70°C"],
}


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    for name, lines in CONTENT.items():
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((72, 72), "\n".join(lines), fontsize=12)
            pdf.save(ROOT / f"{name}.pdf")
    print(f"Created synthetic PDFs in {ROOT}")


if __name__ == "__main__":
    main()
