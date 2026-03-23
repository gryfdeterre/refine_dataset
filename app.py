"""
app.py  —  Dataset Inspector (Flask)

Fully self-contained: no CLI arguments needed.
Open http://localhost:5000, paste your experiment folder path, and go.

Expected structure:
    <experiment>/
        probe/<class>/   *.jpg *.png …
        gallery/<class>/ *.jpg *.png …

Usage
-----
    pip install flask pillow
    python app.py [--port 5000] [--host 127.0.0.1]
"""

import argparse
import io
import shutil

from pathlib import Path
from flask import Flask, jsonify, request, send_file, render_template, session
from PIL import Image

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif", ".webp"}
REFINED_DIRNAME  = "re_inspected"
SECRET_KEY       = "dataset-inspector-secret-2024"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def collect_images(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(
        f for f in folder.iterdir()
        if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS
    )


def collect_class_names(probe_dir: Path, gallery_dir: Path) -> list[str]:
    probe_classes   = {d.name for d in probe_dir.iterdir()   if d.is_dir()}
    gallery_classes = {d.name for d in gallery_dir.iterdir() if d.is_dir()}
    return sorted(probe_classes & gallery_classes)


def get_dirs():
    """Return (probe_dir, gallery_dir) from the session, or (None, None)."""
    exp = session.get("experiment_path")
    if not exp:
        return None, None
    root = Path(exp)
    return root / "probe", root / "gallery"


# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------

app = Flask(__name__)
app.secret_key = SECRET_KEY


@app.route("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------------------
# Session / dataset setup
# ---------------------------------------------------------------------------

@app.route("/api/set_dataset", methods=["POST"])
def api_set_dataset():
    """
    Body: { "path": "/absolute/or/relative/path/to/experiment" }
    Validates that probe/ and gallery/ exist and returns class stats.
    """
    body = request.get_json(force=True)
    raw  = (body.get("path") or "").strip()
    if not raw:
        return jsonify({"error": "No path provided."}), 400

    root = Path(raw).expanduser().resolve()
    if not root.is_dir():
        return jsonify({"error": f"Folder not found: {root}"}), 400

    probe_dir   = root / "probe"
    gallery_dir = root / "gallery"

    if not probe_dir.is_dir():
        return jsonify({"error": f"No 'probe' subfolder found in: {root}"}), 400
    if not gallery_dir.is_dir():
        return jsonify({"error": f"No 'gallery' subfolder found in: {root}"}), 400

    classes = collect_class_names(probe_dir, gallery_dir)
    if not classes:
        return jsonify({"error": "No classes found (probe and gallery share no common subfolders)."}), 400

    session["experiment_path"] = str(root)

    result = []
    for cls in classes:
        result.append({
            "name":          cls,
            "probe_count":   len(collect_images(probe_dir   / cls)),
            "gallery_count": len(collect_images(gallery_dir / cls)),
        })

    return jsonify({
        "path":    str(root),
        "classes": result,
    })


@app.route("/api/dataset_info")
def api_dataset_info():
    """Return current dataset path + classes (restores state on page reload)."""
    probe_dir, gallery_dir = get_dirs()
    if probe_dir is None:
        return jsonify({"loaded": False})

    classes = collect_class_names(probe_dir, gallery_dir)
    result  = []
    for cls in classes:
        result.append({
            "name":          cls,
            "probe_count":   len(collect_images(probe_dir   / cls)),
            "gallery_count": len(collect_images(gallery_dir / cls)),
        })
    return jsonify({
        "loaded":  True,
        "path":    session["experiment_path"],
        "classes": result,
    })


@app.route("/api/clear_dataset", methods=["POST"])
def api_clear_dataset():
    session.pop("experiment_path", None)
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Dataset endpoints (require dataset to be loaded)
# ---------------------------------------------------------------------------

@app.route("/api/class/<class_name>")
def api_class(class_name: str):
    probe_dir, gallery_dir = get_dirs()
    if probe_dir is None:
        return jsonify({"error": "No dataset loaded"}), 400

    probe_imgs   = collect_images(probe_dir   / class_name)
    gallery_imgs = collect_images(gallery_dir / class_name)
    return jsonify({
        "probe":   [p.name for p in probe_imgs],
        "gallery": [g.name for g in gallery_imgs],
    })


@app.route("/api/image_info/<subset>/<class_name>/<image_name>")
def api_image_info(subset: str, class_name: str, image_name: str):
    probe_dir, gallery_dir = get_dirs()
    if probe_dir is None:
        return ("No dataset loaded", 400)

    base = probe_dir if subset == "probe" else gallery_dir if subset == "gallery" else None
    if base is None:
        return ("Bad subset", 400)

    img_path = base / class_name / image_name
    if not img_path.is_file():
        return ("Not found", 404)

    with Image.open(img_path) as img:
        w, h = img.size
    return jsonify({"width": w, "height": h})


@app.route("/api/image/<subset>/<class_name>/<image_name>")
def api_image(subset: str, class_name: str, image_name: str):
    probe_dir, gallery_dir = get_dirs()
    if probe_dir is None:
        return ("No dataset loaded", 400)

    base = probe_dir if subset == "probe" else gallery_dir if subset == "gallery" else None
    if base is None:
        return ("Bad subset", 400)

    img_path = base / class_name / image_name
    if not img_path.is_file():
        return ("Not found", 404)

    size = request.args.get("size", 150, type=int)
    size = min(max(size, 32), 1200)

    img = Image.open(img_path).convert("RGB")
    img.thumbnail((size, size), Image.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return send_file(buf, mimetype="image/png")


@app.route("/api/save", methods=["POST"])
def api_save():
    probe_dir, gallery_dir = get_dirs()
    if probe_dir is None:
        return jsonify({"error": "No dataset loaded"}), 400

    body             = request.get_json(force=True)
    excluded_classes = set(body.get("excluded_classes", []))
    excluded_images  = {tuple(t) for t in body.get("excluded_images", [])}
    renames          = body.get("renames", {})   # {original_name: new_name}

    all_classes  = collect_class_names(probe_dir, gallery_dir)
    refined_root = Path(session["experiment_path"]) / REFINED_DIRNAME

    if refined_root.exists():
        shutil.rmtree(refined_root)
    refined_root.mkdir(parents=True)

    n_copied  = 0
    n_skipped = 0

    for class_name in all_classes:
        if class_name in excluded_classes:
            n_skipped += len(collect_images(probe_dir   / class_name))
            n_skipped += len(collect_images(gallery_dir / class_name))
            continue

        for subset, subset_dir in [("probe", probe_dir), ("gallery", gallery_dir)]:
            dst_class = renames.get(class_name, class_name)   # use renamed folder if set
            dst_dir = refined_root / subset / dst_class
            for img in collect_images(subset_dir / class_name):
                if (subset, class_name, img.name) in excluded_images:
                    n_skipped += 1
                else:
                    dst_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(img, dst_dir / img.name)
                    n_copied += 1

    return jsonify({
        "copied":      n_copied,
        "skipped":     n_skipped,
        "destination": str(refined_root),
    })


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Dataset Inspector")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    print(f"\n  Dataset Inspector")
    print(f"  Open http://{args.host}:{args.port}\n")

    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()