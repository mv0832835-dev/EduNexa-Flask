"""Privacy-Conscious OpenCV Haar Cascade + LBPH Face Recognition Engine.

Security & Privacy guarantees:
1. Requires explicit authorized consent before enrolling any student biometric data.
2. Stores processed grayscale face crops encrypted at rest with HMAC-SHA256 authentication
   inside database/biometrics/ (never inside publicly served static/).
3. Returns confidence scores and clearly flags uncertain/unknown matches so attendance is
   NEVER automatically marked from an uncertain recognition result.
4. Supports instant consent withdrawal and permanent deletion of biometric files + model retraining.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from config import Config
from models.db import execute_db, query_all, query_one
from services.auth_service import get_setting, now_str

try:
    import cv2  # type: ignore

    HAS_CV2 = True
    HAS_LBPH = hasattr(cv2, "face") and hasattr(cv2.face, "LBPHFaceRecognizer_create")
except ImportError:
    cv2 = None  # type: ignore
    HAS_CV2 = False
    HAS_LBPH = False


FACE_SIZE = (160, 160)


def _derive_key(purpose: str = "enc") -> bytes:
    return hashlib.sha256(f"{Config.BIOMETRIC_KEY}::{purpose}".encode("utf-8")).digest()


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt_bytes(plaintext: bytes) -> bytes:
    nonce = os.urandom(16)
    enc_key = _derive_key("enc")
    mac_key = _derive_key("mac")
    stream = _keystream(enc_key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return nonce + tag + ciphertext


def decrypt_bytes(blob: bytes) -> bytes:
    if len(blob) < 48:
        raise ValueError("Corrupted biometric vault record.")
    nonce, tag, ciphertext = blob[:16], blob[16:48], blob[48:]
    enc_key = _derive_key("enc")
    mac_key = _derive_key("mac")
    expected = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Biometric integrity check failed.")
    stream = _keystream(enc_key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


def _load_cascade():
    if not HAS_CV2:
        return None
    cascade_path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
    if not os.path.exists(cascade_path):
        return None
    clf = cv2.CascadeClassifier(cascade_path)
    return clf if not clf.empty() else None


def decode_data_url_image(data_url: str) -> np.ndarray | None:
    if not HAS_CV2 or not data_url:
        return None
    if "," in data_url:
        data_url = data_url.split(",", 1)[1]
    try:
        raw = base64.b64decode(data_url)
    except Exception:
        return None
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return img


def detect_faces_in_image(img: np.ndarray) -> list[tuple[int, int, int, int]]:
    cascade = _load_cascade()
    if cascade is None or img is None:
        return []
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
    gray = cv2.equalizeHist(gray)
    faces = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(64, 64))
    return [(int(x), int(y), int(w), int(h)) for (x, y, w, h) in faces]


def extract_face_crop(img: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    x, y, w, h = box
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
    crop = gray[max(0, y) : y + h, max(0, x) : x + w]
    crop = cv2.resize(crop, FACE_SIZE, interpolation=cv2.INTER_AREA)
    crop = cv2.equalizeHist(crop)
    return crop


def get_ai_status() -> dict[str, Any]:
    active_templates = query_one("SELECT COUNT(*) AS cnt FROM face_templates WHERE is_active = 1 AND consent_given = 1")
    enrolled_students = query_one(
        "SELECT COUNT(DISTINCT student_id) AS cnt FROM face_templates WHERE is_active = 1 AND consent_given = 1"
    )
    cascade_ok = _load_cascade() is not None if HAS_CV2 else False
    return {
        "opencv_available": HAS_CV2,
        "opencv_version": getattr(cv2, "__version__", "N/A") if HAS_CV2 else "Not Installed",
        "haar_cascade_ready": cascade_ok,
        "lbph_available": HAS_LBPH,
        "active_templates": int(active_templates["cnt"] if active_templates else 0),
        "enrolled_students": int(enrolled_students["cnt"] if enrolled_students else 0),
        "auto_distance_threshold": Config.FACE_AUTO_THRESHOLD_DISTANCE,
        "suggest_distance_threshold": Config.FACE_SUGGEST_MAX_DISTANCE,
        "encryption_mode": "HMAC-SHA256 Authenticated Stream Vault",
    }


def _model_file_path() -> Path:
    Config.ensure_dirs()
    return Config.BIOMETRIC_DIR / "lbph_model.bin"


def enroll_student_faces(
    student_id: int,
    images_data_urls: list[str],
    consent_given: bool,
    consent_by: str,
) -> dict[str, Any]:
    if not consent_given:
        return {"ok": False, "error": "Explicit informed consent is required before enrolling biometric data."}
    if not HAS_CV2 or not HAS_LBPH:
        return {"ok": False, "error": "OpenCV Contrib (LBPH) is not installed on this server. Use manual attendance."}
    if not images_data_urls:
        return {"ok": False, "error": "Please capture at least one clear face image."}

    student = query_one("SELECT id, roll_no, full_name FROM students WHERE id = ?", (student_id,))
    if not student:
        return {"ok": False, "error": "Student record not found."}

    crops: list[bytes] = []
    skipped = 0
    for durl in images_data_urls[:8]:
        img = decode_data_url_image(durl)
        if img is None:
            skipped += 1
            continue
        faces = detect_faces_in_image(img)
        if len(faces) != 1:
            skipped += 1
            continue
        crop = extract_face_crop(img, faces[0])
        ok, enc_png = cv2.imencode(".png", crop)
        if not ok:
            skipped += 1
            continue
        crops.append(enc_png.tobytes())

    if not crops:
        return {
            "ok": False,
            "error": "No single clear face detected. Ensure good lighting, look straight at the camera, and capture 1–5 frames.",
        }

    # Deactivate prior templates for clean re-enrollment
    old_templates = query_all("SELECT id, encrypted_sample_path FROM face_templates WHERE student_id = ? AND is_active = 1", (student_id,))
    for ot in old_templates:
        p = Path(ot["encrypted_sample_path"])
        if p.exists() and Config.BIOMETRIC_DIR.resolve() in p.resolve().parents:
            p.unlink(missing_ok=True)
        execute_db("UPDATE face_templates SET is_active = 0, deleted_at = ? WHERE id = ?", (now_str(), ot["id"]))

    # Save encrypted JSON bundle of PNG face crops inside database/biometrics/
    Config.ensure_dirs()
    bundle_payload = json.dumps([base64.b64encode(c).decode("ascii") for c in crops]).encode("utf-8")
    template_hash = hashlib.sha256(bundle_payload).hexdigest()
    encrypted = encrypt_bytes(bundle_payload)
    vault_name = f"tpl_s{student_id}_{uuid.uuid4().hex[:10]}.vault"
    vault_path = Config.BIOMETRIC_DIR / vault_name
    vault_path.write_bytes(encrypted)

    retention_days = int(get_setting("biometric_retention_days", "365") or 365)
    retention_until = (datetime.now() + timedelta(days=retention_days)).strftime("%Y-%m-%d")

    execute_db(
        """INSERT INTO face_templates
           (student_id, template_hash, encrypted_sample_path, sample_count, model_label, algorithm,
            consent_given, consent_by, consent_date, retention_until, is_active, created_at)
           VALUES (?, ?, ?, ?, ?, 'Haar+LBPH-v1', 1, ?, ?, ?, 1, ?)""",
        (student_id, template_hash, str(vault_path), len(crops), int(student_id), consent_by, now_str(), retention_until, now_str()),
    )

    retrain_result = retrain_lbph_model()
    return {
        "ok": True,
        "student_name": student["full_name"],
        "roll_no": student["roll_no"],
        "samples_saved": len(crops),
        "skipped": skipped,
        "retention_until": retention_until,
        "model_trained": retrain_result["ok"],
    }


def delete_student_biometrics(student_id: int) -> dict[str, Any]:
    rows = query_all("SELECT id, encrypted_sample_path FROM face_templates WHERE student_id = ? AND is_active = 1", (student_id,))
    removed = 0
    for r in rows:
        p = Path(r["encrypted_sample_path"])
        if p.exists() and Config.BIOMETRIC_DIR.resolve() in p.resolve().parents:
            p.unlink(missing_ok=True)
        execute_db("UPDATE face_templates SET is_active = 0, consent_given = 0, deleted_at = ? WHERE id = ?", (now_str(), r["id"]))
        removed += 1
    retrain_lbph_model()
    return {"ok": True, "removed": removed}


def retrain_lbph_model() -> dict[str, Any]:
    if not HAS_CV2 or not HAS_LBPH:
        return {"ok": False, "error": "LBPH unavailable"}

    templates = query_all(
        """SELECT ft.student_id, ft.model_label, ft.encrypted_sample_path
           FROM face_templates ft
           JOIN students s ON s.id = ft.student_id
           WHERE ft.is_active = 1 AND ft.consent_given = 1 AND s.is_active = 1"""
    )
    images: list[np.ndarray] = []
    labels: list[int] = []
    for t in templates:
        p = Path(t["encrypted_sample_path"])
        if not p.exists():
            continue
        try:
            payload = decrypt_bytes(p.read_bytes())
            b64_list = json.loads(payload.decode("utf-8"))
            for item in b64_list:
                arr = np.frombuffer(base64.b64decode(item), dtype=np.uint8)
                crop = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
                if crop is not None:
                    images.append(cv2.resize(crop, FACE_SIZE))
                    labels.append(int(t["model_label"]))
        except Exception:
            continue

    model_path = _model_file_path()
    if not images:
        if model_path.exists():
            model_path.unlink(missing_ok=True)
        return {"ok": True, "trained_samples": 0}

    recognizer = cv2.face.LBPHFaceRecognizer_create(radius=1, neighbors=8, grid_x=8, grid_y=8)
    recognizer.train(images, np.array(labels, dtype=np.int32))
    tmp_xml = Config.BIOMETRIC_DIR / "_tmp_model.xml"
    recognizer.write(str(tmp_xml))
    # Encrypt trained model bytes before saving at rest
    model_path.write_bytes(encrypt_bytes(tmp_xml.read_bytes()))
    tmp_xml.unlink(missing_ok=True)
    return {"ok": True, "trained_samples": len(images), "enrolled_labels": len(set(labels))}


def _distance_to_confidence(distance: float) -> float:
    # Friendly bounded confidence score derived from LBPH distance (0 = identical, ~100+ = dissimilar)
    conf = max(0.0, min(99.5, 100.0 - (distance * 0.72)))
    return round(conf, 1)


def recognize_faces_from_frame(data_url: str, department_id: int | None = None) -> dict[str, Any]:
    if not HAS_CV2:
        return {"ok": False, "error": "OpenCV is unavailable on server. Please use manual attendance."}

    img = decode_data_url_image(data_url)
    if img is None:
        return {"ok": False, "error": "Invalid camera frame received."}

    faces = detect_faces_in_image(img)
    if not faces:
        return {"ok": True, "faces_detected": 0, "matches": [], "message": "No face detected in frame. Adjust lighting or position."}

    model_path = _model_file_path()
    recognizer = None
    if HAS_LBPH and model_path.exists():
        try:
            raw_xml = decrypt_bytes(model_path.read_bytes())
            tmp_xml = Config.BIOMETRIC_DIR / f"_load_{uuid.uuid4().hex[:8]}.xml"
            tmp_xml.write_bytes(raw_xml)
            try:
                recognizer = cv2.face.LBPHFaceRecognizer_create()
                recognizer.read(str(tmp_xml))
            finally:
                tmp_xml.unlink(missing_ok=True)
        except Exception:
            recognizer = None

    results = []
    for box in faces:
        crop = extract_face_crop(img, box)
        entry: dict[str, Any] = {
            "box": {"x": box[0], "y": box[1], "w": box[2], "h": box[3]},
            "student_id": None,
            "roll_no": None,
            "full_name": "Unknown Face",
            "distance": None,
            "confidence": 0.0,
            "match_level": "unknown",
            "requires_manual_verify": True,
        }
        if recognizer is not None:
            try:
                label, dist = recognizer.predict(crop)
                dist = float(dist)
                conf = _distance_to_confidence(dist)
                entry["distance"] = round(dist, 2)
                entry["confidence"] = conf
                if dist <= Config.FACE_SUGGEST_MAX_DISTANCE:
                    st = query_one(
                        """SELECT s.id, s.roll_no, s.full_name, s.branch, s.section, s.department_id
                           FROM students s
                           JOIN face_templates ft ON ft.student_id = s.id AND ft.is_active = 1 AND ft.consent_given = 1
                           WHERE s.id = ? AND s.is_active = 1""",
                        (int(label),),
                    )
                    if st and (department_id is None or st["department_id"] == department_id):
                        entry["student_id"] = st["id"]
                        entry["roll_no"] = st["roll_no"]
                        entry["full_name"] = st["full_name"]
                        entry["branch"] = st["branch"]
                        if dist <= Config.FACE_AUTO_THRESHOLD_DISTANCE:
                            entry["match_level"] = "high_confidence"
                            entry["requires_manual_verify"] = False
                        else:
                            entry["match_level"] = "uncertain"
                            entry["requires_manual_verify"] = True
            except Exception:
                pass
        results.append(entry)

    return {
        "ok": True,
        "faces_detected": len(results),
        "model_loaded": recognizer is not None,
        "matches": results,
    }
