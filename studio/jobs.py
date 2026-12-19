"""Background work: YouTube sync, Analytics sync, resumable upload, scheduling, periodic scheduler."""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

from .db import now
from .services import _int, _thumb, Conflict, NotFound, ValidationError
from .youtube import AuthRevoked, QuotaExceeded, YouTubeError, map_video_status, parse_duration


def _fail_status(e):
    if isinstance(e, QuotaExceeded):
        return "quota"
    if isinstance(e, AuthRevoked):
        return "needs_reauth"
    return "error"


# ------------------------------------------------------------------ sync
def sync_channel(st, channel_id, analytics=True, force_analytics=False):
    """Pull channel info, videos and (periodically) analytics from YouTube. Returns a summary dict."""
    db = st.db()
    started = now()
    try:
        ch = db.one("SELECT * FROM youtube_channels WHERE id=?", (channel_id,))
        if not ch:
            raise NotFound("Kênh không tồn tại")
        if ch["is_demo"] or not ch["youtube_channel_id"] or not ch["google_account_id"]:
            raise Conflict("Kênh chưa kết nối YouTube nên không thể đồng bộ.")
        acc = ch["google_account_id"]
        summary = {"videos": 0, "analytics_days": 0}
        try:
            items = st.google.my_channels(acc)
            mine = next((i for i in items if i["id"] == ch["youtube_channel_id"]), None)
            if not mine:
                raise YouTubeError(403, "channel_mismatch",
                                   "Tài khoản Google này không còn quyền với kênh (hoặc đang chọn kênh/brand account khác). Hãy kết nối lại và chọn đúng kênh.")
            sn, stt = mine.get("snippet", {}), mine.get("statistics", {})
            uploads = mine.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
            db.run("UPDATE youtube_channels SET title=?, handle=?, thumbnail_url=?, uploads_playlist_id=?, subscriber_count=?, view_count=?, video_count=?, updated_at=? WHERE id=?",
                   (sn.get("title", ch["title"]), sn.get("customUrl"), _thumb(sn), uploads, _int(stt.get("subscriberCount")), _int(stt.get("viewCount")), _int(stt.get("videoCount")), now(), channel_id))
            if uploads:
                ids = st.google.uploads(acc, uploads)
                summary["videos"] = _upsert_videos(st, db, channel_id, st.google.videos(acc, ids))
            if analytics:
                last = ch["last_analytics_at"]
                due = force_analytics or not last or datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ") < datetime.utcnow() - timedelta(hours=6)
                if due:
                    try:
                        summary["analytics_days"] = _sync_analytics(st, db, channel_id, acc)
                    except QuotaExceeded:
                        raise
                    except AuthRevoked:
                        raise
                    except YouTubeError as e:  # analytics scope/permission problems must not hide the video sync
                        st.log_sync(db, channel_id, "analytics", "error", 0, str(e), started)
            db.run("UPDATE youtube_channels SET sync_status='ok', last_synced_at=?, last_error=NULL WHERE id=?", (now(), channel_id))
            st.log_sync(db, channel_id, "channel", "ok", summary["videos"], f"{summary['videos']} video, {summary['analytics_days']} ngày analytics", started)
        except (YouTubeError, Exception) as e:
            status = _fail_status(e)
            db.run("UPDATE youtube_channels SET sync_status=?, last_error=? WHERE id=?", (status, str(e)[:500], channel_id))
            st.log_sync(db, channel_id, "channel", status, 0, str(e), started)
            raise
        return summary
    finally:
        db.close()
        st.bus.publish("channels")
        st.bus.publish("videos")
        st.bus.publish("sync")


def _upsert_videos(st, db, channel_id, resources):
    n = 0
    for res in resources:
        sn, stt, cd = res.get("snippet", {}), res.get("statistics", {}), res.get("contentDetails", {})
        m = map_video_status(res)
        row = db.one("SELECT id, production_status, scheduled_at FROM videos WHERE youtube_video_id=?", (res["id"],))
        new_status = m["production_status"]
        if row:
            if new_status is None:
                # YouTube says: not scheduled and not public. Anything previously confirmed is no longer true.
                new_status = "planned" if row["production_status"] in ("scheduled", "published") else row["production_status"]
            sched = m["youtube_publish_at"] or m["published_at"] or row["scheduled_at"]
            db.run("UPDATE videos SET title=?, description=?, tags=?, thumbnail_url=?, production_status=?, youtube_status=?, youtube_publish_at=?, published_at=?, scheduled_at=?, "
                   "view_count=?, like_count=?, comment_count=?, upload_state=CASE WHEN upload_state IN ('processing','uploading') THEN 'done' ELSE upload_state END, "
                   "last_youtube_sync_at=?, last_error=NULL, updated_at=? WHERE id=?",
                   (sn.get("title", ""), sn.get("description", ""), json.dumps(sn.get("tags", []), ensure_ascii=False), _thumb(sn), new_status, m["youtube_status"], m["youtube_publish_at"],
                    m["published_at"], sched, _int(stt.get("viewCount")), _int(stt.get("likeCount")), _int(stt.get("commentCount")), now(), now(), row["id"]))
            if new_status != row["production_status"] and new_status in ("scheduled", "published"):
                db.run("INSERT INTO publishing_schedules(video_id, planned_at, youtube_publish_at, state, created_at) VALUES (?,?,?,?,?)",
                       (row["id"], sched or now(), m["youtube_publish_at"], new_status, now()))
        else:
            import uuid

            vid = str(uuid.uuid4())
            ctype = "short" if 0 < parse_duration(cd.get("duration")) <= 180 else "long"
            status = new_status or "approved"
            sched = m["youtube_publish_at"] or m["published_at"]
            db.run("INSERT INTO videos(id, channel_id, title, description, tags, content_type, thumbnail_url, production_status, youtube_status, youtube_video_id, youtube_publish_at, "
                   "scheduled_at, published_at, upload_state, view_count, like_count, comment_count, last_youtube_sync_at, created_at, updated_at) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'done',?,?,?,?,?,?)",
                   (vid, channel_id, sn.get("title", ""), sn.get("description", ""), json.dumps(sn.get("tags", []), ensure_ascii=False), ctype, _thumb(sn), status, m["youtube_status"],
                    res["id"], m["youtube_publish_at"], sched, m["published_at"], _int(stt.get("viewCount")), _int(stt.get("likeCount")), _int(stt.get("commentCount")), now(), now(), now()))
        n += 1
    return n


def _sync_analytics(st, db, channel_id, account_id):
    end = datetime.now(timezone.utc).date() - timedelta(days=1)
    start = end - timedelta(days=45)
    rows = st.google.analytics_daily(account_id, start.isoformat(), end.isoformat())
    for day, views, minutes, gained, lost in rows:
        db.run("INSERT INTO analytics_snapshots(channel_id, day, views, minutes_watched, subscribers_gained, subscribers_lost, fetched_at) VALUES (?,?,?,?,?,?,?) "
               "ON CONFLICT(channel_id, day) DO UPDATE SET views=excluded.views, minutes_watched=excluded.minutes_watched, "
               "subscribers_gained=excluded.subscribers_gained, subscribers_lost=excluded.subscribers_lost, fetched_at=excluded.fetched_at",
               (channel_id, day, int(views), int(minutes), int(gained), int(lost), now()))
    db.run("UPDATE youtube_channels SET last_analytics_at=? WHERE id=?", (now(), channel_id))
    return len(rows)


def sync_all(st):
    db = st.db()
    try:
        ids = [r["id"] for r in db.all("SELECT c.id FROM youtube_channels c JOIN google_accounts a ON a.id=c.google_account_id "
                                       "WHERE c.managed=1 AND c.is_demo=0 AND a.status='connected'")]
    finally:
        db.close()
    out = {}
    for cid in ids:
        try:
            out[cid] = sync_channel(st, cid)
        except QuotaExceeded as e:
            out[cid] = {"error": "quota"}
            break  # quota is per project: stop hammering the API
        except Exception as e:  # already logged in sync_channel
            out[cid] = {"error": str(e)}
    return out


# ------------------------------------------------------------------ upload / schedule
def start_upload(st, video_id, task_id=None, schedule=True):
    """Claim the video atomically (prevents duplicate uploads) and run the upload in a worker thread."""
    db = st.db()
    try:
        v = db.one("SELECT v.*, c.google_account_id, c.youtube_channel_id, c.is_demo FROM videos v JOIN youtube_channels c ON c.id=v.channel_id WHERE v.id=?", (video_id,))
        if not v:
            raise NotFound("Video không tồn tại")
        if v["is_demo"] or not v["youtube_channel_id"] or not v["google_account_id"]:
            raise Conflict("Kênh của video chưa kết nối YouTube.")
        if v["youtube_video_id"]:
            raise Conflict("Video đã được upload (youtube_video_id đã tồn tại).")
        if v["production_status"] not in ("approved", "planned", "failed"):
            raise Conflict("Chỉ upload video ở trạng thái Approved/Planned (hoặc Failed để thử lại).")
        if not v["video_file_path"]:
            raise ValidationError("Video chưa có file (video_file_path trong MEDIA_DIR).", "video_file_path")
        path = st.resolve_media(v["video_file_path"])
        if not path.is_file():
            raise ValidationError(f"Không thấy file: {v['video_file_path']}", "video_file_path")
        n = db.run("UPDATE videos SET upload_state='uploading', upload_progress=0, last_error=NULL, updated_at=? WHERE id=? "
                   "AND upload_state NOT IN ('uploading','processing') AND youtube_video_id IS NULL", (now(), video_id))
        if not n:
            raise Conflict("Video đang được upload.")
        st.audit(db, "system", "upload.start", video_id, v["video_file_path"])
    finally:
        db.close()
    st.bus.publish("videos", {"id": video_id})
    t = threading.Thread(target=_upload_worker, args=(st, video_id, task_id, schedule), daemon=True, name="upload-" + video_id[:8])
    t.start()
    return t


def build_upload_meta(st, v, schedule=True):
    status = {"privacyStatus": "private", "selfDeclaredMadeForKids": bool(v["made_for_kids"])}
    if schedule and v["scheduled_at"] and v["scheduled_at"] > now():
        status["publishAt"] = v["scheduled_at"]
    return {"snippet": {"title": v["title"], "description": v["description"], "tags": json.loads(v["tags"] or "[]"),
                        "categoryId": st.cfg.default_category_id}, "status": status}


def _upload_worker(st, video_id, task_id, schedule):
    db = st.db()
    last = [0.0]
    try:
        v = db.one("SELECT v.*, c.google_account_id FROM videos v JOIN youtube_channels c ON c.id=v.channel_id WHERE v.id=?", (video_id,))
        acc = v["google_account_id"]
        meta = build_upload_meta(st, v, schedule)

        def progress(p):
            if time.time() - last[0] < 1.0 and p < 100:
                return
            last[0] = time.time()
            db.run("UPDATE videos SET upload_progress=? WHERE id=?", (p, video_id))
            st.bus.publish("upload", {"id": video_id, "progress": p})
            if task_id:
                st.update_task_system(task_id, "running", f"Đang upload {p}%", p)

        res = st.google.upload_video(acc, meta, st.resolve_media(v["video_file_path"]), progress=progress)
        # persist the YouTube id immediately: a later failure must never trigger a second upload
        db.run("UPDATE videos SET youtube_video_id=?, upload_state='processing', upload_progress=100, updated_at=? WHERE id=?", (res["id"], now(), video_id))
        if v["thumbnail_path"]:
            try:
                p = st.resolve_media(v["thumbnail_path"])
                st.google.set_thumbnail(acc, res["id"], p.read_bytes(), "image/png" if p.suffix.lower() == ".png" else "image/jpeg")
            except Exception as e:
                st.log_sync(db, v["channel_id"], "upload", "error", 0, "Thumbnail: " + str(e))
        _verify_after_write(st, db, video_id, acc, res["id"])
        st.log_sync(db, v["channel_id"], "upload", "ok", 1, f"Upload {res['id']}")
        if task_id:
            st.update_task_system(task_id, "done", "Upload hoàn tất và đã xác minh với YouTube")
    except Exception as e:
        msg = str(e)[:500]
        row = db.one("SELECT youtube_video_id, channel_id FROM videos WHERE id=?", (video_id,))
        if row and row["youtube_video_id"]:
            db.run("UPDATE videos SET upload_state='failed', last_error=?, updated_at=? WHERE id=?", (msg, now(), video_id))
        else:
            db.run("UPDATE videos SET upload_state='failed', production_status='failed', last_error=?, updated_at=? WHERE id=?", (msg, now(), video_id))
        if row:
            st.log_sync(db, row["channel_id"], "upload", _fail_status(e), 0, msg)
        if task_id:
            st.update_task_system(task_id, "failed", msg)
    finally:
        db.close()
        st.bus.publish("videos", {"id": video_id})
        st.bus.publish("sync")


def _verify_after_write(st, db, video_id, acc, yt_id):
    """YouTube is the authority: re-read the resource and derive status only from it."""
    res = st.google.videos(acc, [yt_id])
    if not res:
        raise YouTubeError(404, "not_found_after_write", "YouTube chưa trả video sau khi ghi")
    m = map_video_status(res[0])
    row = db.one("SELECT production_status, scheduled_at FROM videos WHERE id=?", (video_id,))
    status = m["production_status"] or row["production_status"] if row["production_status"] != "failed" else (m["production_status"] or "approved")
    sched = m["youtube_publish_at"] or m["published_at"] or row["scheduled_at"]
    db.run("UPDATE videos SET production_status=?, youtube_status=?, youtube_publish_at=?, published_at=?, scheduled_at=?, upload_state='done', last_youtube_sync_at=?, updated_at=? WHERE id=?",
           (status, m["youtube_status"], m["youtube_publish_at"], m["published_at"], sched, now(), now(), video_id))
    if status in ("scheduled", "published"):
        db.run("INSERT INTO publishing_schedules(video_id, planned_at, youtube_publish_at, state, created_at) VALUES (?,?,?,?,?)",
               (video_id, sched or now(), m["youtube_publish_at"], status, now()))
    return status


def schedule_existing(st, video_id, publish_at, task_id=None):
    """Set publishAt on a video already uploaded (private). Status becomes 'scheduled' only after YouTube confirms."""
    db = st.db()
    try:
        v = db.one("SELECT v.*, c.google_account_id FROM videos v JOIN youtube_channels c ON c.id=v.channel_id WHERE v.id=?", (video_id,))
        if not v:
            raise NotFound("Video không tồn tại")
        if not v["youtube_video_id"]:
            raise Conflict("Video chưa upload lên YouTube; hãy upload (kèm thời gian đăng) trước.")
        if v["production_status"] == "published":
            raise Conflict("Video đã xuất bản.")
        if not publish_at or publish_at <= now():
            raise ValidationError("Thời gian đăng phải ở tương lai", "scheduled_at")
        acc = v["google_account_id"]
        cur = st.google.videos(acc, [v["youtube_video_id"]])
        if not cur:
            raise NotFound("Không thấy video trên YouTube")
        st.google.update_publish_at(acc, cur[0], publish_at)
        db.run("UPDATE videos SET scheduled_at=? WHERE id=?", (publish_at, video_id))
        status = _verify_after_write(st, db, video_id, acc, v["youtube_video_id"])
        st.log_sync(db, v["channel_id"], "schedule", "ok", 1, f"{v['youtube_video_id']} -> {status}")
        if task_id:
            st.update_task_system(task_id, "done" if status == "scheduled" else "failed",
                                  "YouTube xác nhận đã lên lịch" if status == "scheduled" else "YouTube chưa xác nhận lịch (status=" + status + ")")
        return status
    except Exception as e:
        if task_id:
            st.update_task_system(task_id, "failed", str(e))
        raise
    finally:
        db.close()
        st.bus.publish("videos", {"id": video_id})


# ------------------------------------------------------------------ scheduler
def scheduler_loop(st):
    interval = max(5, st.cfg.sync_interval_min) * 60
    next_run = time.time() + 20
    while not st.stop.is_set():
        if time.time() >= next_run:
            try:
                sync_all(st)
            except Exception:
                pass
            next_run = time.time() + interval
        st.stop.wait(5)


def start_scheduler(st):
    if st.cfg.disable_background or not st.cfg.google_configured:
        return None
    t = threading.Thread(target=scheduler_loop, args=(st,), daemon=True, name="scheduler")
    t.start()
    return t
