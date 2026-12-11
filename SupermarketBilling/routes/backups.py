from datetime import datetime, timezone
import os
import sqlite3
from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    send_from_directory,
    url_for,
)

from models import db

backups_bp = Blueprint("backups", __name__, url_prefix="/backups")


def _sqlite_copy(src_path, dest_path):
    """Safely copy a SQLite database using the online backup API."""
    src_conn = sqlite3.connect(src_path)
    dest_conn = sqlite3.connect(dest_path)
    try:
        with dest_conn:
            src_conn.backup(dest_conn)
    finally:
        dest_conn.close()
        src_conn.close()


def ensure_daily_backup(app):
    """Create one automatic daily backup if today's backup does not yet exist."""
    if os.environ.get("VERCEL"):
        return None
    db_path = app.config.get("DATABASE_PATH")
    backup_dir = app.config.get("BACKUP_DIR")
    if not db_path or not backup_dir or not os.path.exists(db_path):
        return None
    os.makedirs(backup_dir, exist_ok=True)
    today_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    auto_name = f"supermarket_auto_{today_str}.db"
    auto_path = os.path.join(backup_dir, auto_name)
    if not os.path.exists(auto_path):
        _sqlite_copy(db_path, auto_path)
    return auto_name


def _list_backups(backup_dir):
    """Return sorted list of .db backup metadata dicts (newest first)."""
    if not os.path.exists(backup_dir):
        return []
    entries = []
    for fname in os.listdir(backup_dir):
        if fname.endswith(".db"):
            fpath = os.path.join(backup_dir, fname)
            if os.path.isfile(fpath):
                stat = os.stat(fpath)
                entries.append(
                    {
                        "filename": fname,
                        "size_kb": round(stat.st_size / 1024, 1),
                        "modified": datetime.fromtimestamp(
                            stat.st_mtime, tz=timezone.utc
                        ),
                        "kind": "Auto" if "_auto_" in fname else (
                            "Pre-Restore" if "_prerestore_" in fname else "Manual"
                        ),
                    }
                )
    entries.sort(key=lambda x: x["modified"], reverse=True)
    return entries


@backups_bp.route("/")
def index():
    """Backup & Recovery management page."""
    backup_dir = current_app.config["BACKUP_DIR"]
    backups = _list_backups(backup_dir)
    return render_template(
        "backups.html",
        active_nav="backups",
        backups=backups,
    )


@backups_bp.route("/create", methods=["POST"])
def create_backup():
    """Create a manual timestamped SQLite backup."""
    db_path = current_app.config["DATABASE_PATH"]
    backup_dir = current_app.config["BACKUP_DIR"]
    try:
        os.makedirs(backup_dir, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        filename = f"supermarket_manual_{stamp}.db"
        dest_path = os.path.join(backup_dir, filename)
        # Ensure unique filename if called twice in same second
        counter = 1
        while os.path.exists(dest_path):
            filename = f"supermarket_manual_{stamp}_{counter}.db"
            dest_path = os.path.join(backup_dir, filename)
            counter += 1
        _sqlite_copy(db_path, dest_path)
        flash(f"Manual backup '{filename}' created successfully.", "success")
    except Exception as exc:
        flash(f"Backup failed: {exc}", "danger")
    return redirect(url_for("backups.index"))


@backups_bp.route("/download/<path:filename>")
def download_backup(filename):
    """Download a backup file safely."""
    safe_name = os.path.basename(filename)
    if not safe_name.endswith(".db"):
        flash("Invalid backup filename.", "danger")
        return redirect(url_for("backups.index"))
    return send_from_directory(
        current_app.config["BACKUP_DIR"], safe_name, as_attachment=True
    )


@backups_bp.route("/restore/<path:filename>", methods=["POST"])
def restore_backup(filename):
    """Restore the SQLite database from a chosen backup after creating a safety backup."""
    backup_dir = current_app.config["BACKUP_DIR"]
    db_path = current_app.config["DATABASE_PATH"]
    safe_name = os.path.basename(filename)
    src_path = os.path.join(backup_dir, safe_name)

    if not safe_name.endswith(".db") or not os.path.isfile(src_path):
        flash("Selected backup file does not exist.", "danger")
        return redirect(url_for("backups.index"))

    try:
        # 1. Never lose current state: create a pre-restore safety backup
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        safety_name = f"supermarket_prerestore_{stamp}.db"
        safety_path = os.path.join(backup_dir, safety_name)
        if os.path.exists(db_path):
            _sqlite_copy(db_path, safety_path)

        # 2. Dispose active SQLAlchemy connections before overwriting
        db.session.remove()
        db.engine.dispose()

        # 3. Restore via SQLite online backup API
        _sqlite_copy(src_path, db_path)
        flash(
            f"Database restored from '{safe_name}'. Safety backup saved as '{safety_name}'.",
            "success",
        )
    except Exception as exc:
        flash(f"Restore failed: {exc}", "danger")

    return redirect(url_for("backups.index"))

