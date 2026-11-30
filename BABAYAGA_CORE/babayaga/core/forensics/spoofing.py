import os
import subprocess
import tempfile
from collections import defaultdict


class SpoofingDetector:
    @staticmethod
    def audit_qr_spoofing(pdf_path: str) -> dict:
        """
        Audita el archivo PDF por página usando herramientas empíricas (pdfimages + pdftoppm + zbarimg):
        1. Inspecciona las imágenes reales por página (detectando capas /SMask o múltiples imágenes por página).
        2. Decodifica los códigos QR página por página (evitando confundir QR de Pág. 1 y Pág. 2).
        3. Marca anomalía únicamente si existen >1 QR distintos en la misma página o capas /SMask ocultas.
        """
        if not os.path.exists(pdf_path):
            return {"status": "error", "message": f"Archivo no encontrado: {pdf_path}"}

        try:
            # 1. Inventario real de imágenes por página vía pdfimages -list
            res_imgs = subprocess.run(
                ["pdfimages", "-list", pdf_path],
                capture_output=True, text=True, timeout=30
            )
            imgs_por_pagina = defaultdict(int)
            smasks_encontradas = 0
            for line in res_imgs.stdout.splitlines()[2:]:
                parts = line.split()
                if len(parts) >= 3 and parts[0].isdigit():
                    page_num = int(parts[0])
                    img_type = parts[2].lower()
                    if img_type == "smask":
                        smasks_encontradas += 1
                    else:
                        imgs_por_pagina[page_num] += 1

            # 2. Lectura real de códigos QR página por página vía pdftoppm + zbarimg
            qrs_por_pagina = {}
            multi_qr_misma_pagina = False
            with tempfile.TemporaryDirectory() as tmpdir:
                prefix = os.path.join(tmpdir, "page")
                subprocess.run(
                    ["pdftoppm", "-png", "-r", "150", pdf_path, prefix],
                    capture_output=True, text=True, timeout=60
                )
                for fn in sorted(os.listdir(tmpdir)):
                    if not fn.endswith(".png"):
                        continue
                    res_qr = subprocess.run(
                        ["zbarimg", "-q", os.path.join(tmpdir, fn)],
                        capture_output=True, text=True, timeout=30
                    )
                    qrs = [
                        line.split("QR-Code:", 1)[1].strip()
                        for line in res_qr.stdout.splitlines()
                        if line.startswith("QR-Code:")
                    ]
                    qrs_por_pagina[fn] = qrs
                    if len(set(qrs)) > 1:
                        multi_qr_misma_pagina = True

            has_anomaly = multi_qr_misma_pagina or (smasks_encontradas > 0)
            return {
                "status": "success",
                "pdf": os.path.basename(pdf_path),
                "qr_spoofing_detected": has_anomaly,
                "multi_qr_same_page": multi_qr_misma_pagina,
                "smasks_found": smasks_encontradas,
                "images_per_page": dict(imgs_por_pagina),
                "qrs_per_page": qrs_por_pagina,
                "diagnosis": (
                    "ANOMALÍA ESTRUCTURAL DETECTADA (múltiples QR en misma página o capas /SMask)"
                    if has_anomaly else "Estructura limpia (1 capa por página, sin QR duplicados en misma página)"
                )
            }
        except Exception as e:
            return {"status": "error", "message": f"Error en el análisis de QR/capas: {str(e)}"}
