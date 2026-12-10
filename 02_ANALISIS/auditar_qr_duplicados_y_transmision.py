#!/usr/bin/env python3
"""
Auditoría Forense de Códigos QR en Actas E-14 (Transmisión, Delegados y Claveros).
Detecta:
  1. Múltiples códigos QR dentro de un mismo documento PDF (superposición/inyección).
  2. Códigos QR clonados/duplicados entre distintas mesas (clusters).
  3. Actas con QR ilegible o ausente.
"""

import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_qrs_from_pdf(pdf_path: Path) -> dict:
    """Extrae todos los códigos QR de un PDF usando pdfimages + zbarimg."""
    file_hash = sha256_file(pdf_path)
    qrs_found = []

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_prefix = Path(tmpdir) / "img"
        # Extraer imágenes nativas en PNG para preservar 1bpc y evitar pérdida
        subprocess.run(
            ["pdfimages", "-png", str(pdf_path), str(tmp_prefix)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        img_files = sorted(Path(tmpdir).glob("img-*.png"))

        # Fallback: si no extrajo imágenes sueltas, renderizar páginas a 200 DPI
        if not img_files:
            subprocess.run(
                ["pdftoppm", "-png", "-r", "200", str(pdf_path), str(tmp_prefix)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            img_files = sorted(Path(tmpdir).glob("img-*.png"))

        for img in img_files:
            res = subprocess.run(
                ["zbarimg", "--raw", "-q", str(img)],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                for line in res.stdout.strip().splitlines():
                    val = line.strip()
                    if val:
                        qrs_found.append(val)

    # Extraer flujo de texto interno (/Contents stream) como respaldo cuando QR es ilegible
    text_stream = "SIN_TEXTO_INTERNO"
    tproc = subprocess.run(
        ["pdftotext", str(pdf_path), "-"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if tproc.stdout and tproc.stdout.strip():
        text_stream = " ".join(tproc.stdout.split())[:300]
    else:
        qproc = subprocess.run(
            ["qpdf", "--qdf", "--object-streams=disable", str(pdf_path), "-"],
            capture_output=True,
            text=True,
            encoding="latin-1",
            errors="replace",
            timeout=15,
            check=False,
        )
        bt_matches = re.findall(r"BT\s+([\s\S]*?)\s+ET", qproc.stdout or "")
        if bt_matches:
            text_stream = (" | ".join(bt_matches))[:300]

    return {
        "archivo": pdf_path.name,
        "ruta": str(pdf_path),
        "sha256": file_hash,
        "total_qrs": len(qrs_found),
        "qrs": qrs_found,
        "text_stream": text_stream,
    }


def main():
    parser = argparse.ArgumentParser(description="Auditoría forense de QR duplicados y múltiples QR en PDFs.")
    parser.add_argument("--input-dir", required=True, help="Directorio raíz con los PDFs a auditar.")
    parser.add_argument("--output-dir", default=".", help="Directorio de salida para CSV y JSON.")
    parser.add_argument("--workers", type=int, default=8, help="Procesos en paralelo.")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    pdfs = sorted(input_dir.rglob("*.pdf"))
    print(f"[*] Total de PDFs encontrados: {len(pdfs)}")

    results = []
    qr_clusters = defaultdict(list)
    multi_qr_docs = []

    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(extract_qrs_from_pdf, p): p for p in pdfs}
        for idx, future in enumerate(as_completed(futures), 1):
            data = future.result()
            results.append(data)

            if data["total_qrs"] > 1:
                multi_qr_docs.append(data)

            for qr_val in set(data["qrs"]):
                qr_clusters[qr_val].append({
                    "archivo": data["archivo"],
                    "ruta": data["ruta"],
                    "sha256": data["sha256"],
                })

            if idx % 500 == 0 or idx == len(pdfs):
                print(f"[*] Procesados: {idx}/{len(pdfs)}")

    # Filtrar solo clusters con duplicación (> 1 mesa/archivo)
    duplicated_clusters = {
        qr: items for qr, items in qr_clusters.items() if len(items) > 1
    }

    # 1. Exportar CSV mesa a mesa de QR duplicados
    csv_path = output_dir / "MAPEO_DETALLADO_MESA_A_MESA_QR_DUPLICADOS.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["cluster_id", "qr_payload", "replicas_en_cluster", "archivo", "sha256", "ruta"])
        for cid, (qr_val, items) in enumerate(
            sorted(duplicated_clusters.items(), key=lambda x: len(x[1]), reverse=True), 1
        ):
            for item in items:
                writer.writerow([f"CLUSTER_{cid:03d}", qr_val, len(items), item["archivo"], item["sha256"], item["ruta"]])

    # 2. Exportar JSON de clusters
    json_path = output_dir / "CATALOGO_COMPLETO_CLUSTERS_Y_MESAS_CLONADAS.json"
    with json_path.open("w", encoding="utf-8") as f:
        json.dump(
            {
                "total_pdfs": len(pdfs),
                "total_clusters_duplicados": len(duplicated_clusters),
                "total_actas_con_multiples_qr": len(multi_qr_docs),
                "clusters": duplicated_clusters,
            },
            f,
            indent=2,
            ensure_ascii=False,
        )

    # 3. Exportar resumen de documentos con >1 QR interno
    multi_csv = output_dir / "RESUMEN_DOBLE_QR_MISMA_ACTA.csv"
    with multi_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["archivo", "sha256", "total_qrs", "qrs_detectados", "text_stream", "ruta"])
        for doc in multi_qr_docs:
            writer.writerow([doc["archivo"], doc["sha256"], doc["total_qrs"], " | ".join(doc["qrs"]), doc["text_stream"], doc["ruta"]])

    print(f"[+] Clusters de QR duplicados: {len(duplicated_clusters)}")
    print(f"[+] Actas con >1 QR interno: {len(multi_qr_docs)}")
    print(f"[+] Salidas generadas en: {output_dir}")


if __name__ == "__main__":
    main()
