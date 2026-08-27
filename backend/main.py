
# """
# Kural 1-Way — backend.

# Implements the upload / job-polling contract the frontend expects,
# performs real speech-to-text transcription + summarization via the
# Gemini API (google-genai SDK), and persists every submission to MongoDB.

#   POST /api/upload              -> accepts audio (multipart) or typed text, returns a job_id
#   GET  /api/job/{job_id}        -> returns job status; "completed" once processing finishes
#   GET  /api/dashboard/stats     -> overview counts + submissions-per-day trend
#   GET  /api/dashboard/submissions -> paginated/filterable submissions table

# Audio pipeline (batch/scheduler design):
#   Recording arrives -> stored in GridFS immediately, submission doc created
#   with status="pending" -> /api/upload returns job_id right away (frontend
#   contract unchanged).

#   A background scheduler (APScheduler) runs every BATCH_INTERVAL_MINUTES.
#   On each tick:
#     - if a batch is already "running", skip this tick (lock)
#     - otherwise pick the oldest BATCH_SIZE "pending" audio recordings
#     - create a batch doc, mark those recordings "processing"
#     - process them one by one: transcribe -> save transcript ->
#       summarize -> save summary -> mark "completed" (or "failed" on error,
#       without aborting the rest of the batch)
#     - mark the batch "completed" (all ok), "partial" (some failed), or
#       "failed" (all failed)

# Text submissions are unaffected — they still complete instantly via a
# FastAPI BackgroundTask, since there's nothing to transcribe.

# """

# import os
# import re
# import uuid
# from datetime import datetime, timedelta, timezone
# from io import BytesIO
# from pathlib import Path
# from typing import Optional

# from apscheduler.schedulers.background import BackgroundScheduler
# from bson import ObjectId
# from dotenv import load_dotenv
# from fastapi import (
#     BackgroundTasks,
#     Body,
#     FastAPI,
#     File,
#     Form,
#     HTTPException,
#     Query,
#     Request,
#     UploadFile,
# )
# from fastapi.middleware.cors import CORSMiddleware
# from fastapi.responses import StreamingResponse
# from google import genai
# from google.genai import types
# from pydantic import BaseModel
# from pymongo import MongoClient
# from pymongo.collection import Collection
# import certifi
# import requests
# import gridfs

# from report import build_report_pdf, parse_report_datetime

# load_dotenv()

# app = FastAPI(title="Kural 1-Way API")

# # Allow the local Vite dev server (and any origin, for demo simplicity) to call this API.
# app.add_middleware(
#     CORSMiddleware,
#     allow_origins=["*"],
#     allow_credentials=True,
#     allow_methods=["*"],
#     allow_headers=["*"],
# )

# UPLOAD_DIR = Path(__file__).parent / "uploads"
# UPLOAD_DIR.mkdir(exist_ok=True)

# # Hardcoded for now — will come from an auth/session/client-lookup once
# # this product supports more than one client.
# CLIENT_NAME = "Pothys"

# # Batch/scheduler tuning — matches the "5 recordings every 5 minutes" design.
# BATCH_SIZE = 5
# BATCH_INTERVAL_MINUTES = 1

# # ---------------------------------------------------------------------------
# # MongoDB
# # ---------------------------------------------------------------------------

# MONGODB_URI = os.getenv("MONGODB_URI")
# MONGODB_DB_NAME = os.getenv("MONGODB_DB_NAME", "kural_oneway")

# mongo_client = MongoClient(MONGODB_URI,tlsCAFile=certifi.where())
# db = mongo_client[MONGODB_DB_NAME]
# submissions: Collection = db["feedback_submissions"]
# visitor_locations: Collection = db["visitor_locations"]
# batches: Collection = db["recording_batches"]
# fs = gridfs.GridFS(db, collection="audio_files")  # audio blobs live in audio_files.files / audio_files.chunks


# @app.on_event("startup")
# def ensure_indexes():
#     submissions.create_index("job_id", unique=True)
#     submissions.create_index([("client_name", 1), ("created_at", -1)])
#     submissions.create_index([("kind", 1), ("status", 1), ("created_at", 1)])
#     visitor_locations.create_index([("created_at", -1)])
#     batches.create_index("batch_id", unique=True)
#     batches.create_index("status")

# IST = timezone(timedelta(hours=5, minutes=30))
# def ist_now() -> datetime:
#     return datetime.now(IST)


# def reverse_geocode_place_name(latitude: Optional[float], longitude: Optional[float]) -> Optional[str]:
#     if latitude is None or longitude is None:
#         return None

#     try:
#         response = requests.get(
#             "https://nominatim.openstreetmap.org/reverse",
#             params={
#                 "lat": latitude,
#                 "lon": longitude,
#                 "format": "jsonv2",
#                 "addressdetails": 1,
#             },
#             headers={"User-Agent": "KuralOneWay/1.0"},
#             timeout=10,
#         )
#         response.raise_for_status()
#         data = response.json()
#         address = data.get("address") or {}

#         local_place = next(
#             (
#                 value
#                 for value in [
#                     address.get("village"),
#                     address.get("hamlet"),
#                     address.get("locality"),
#                     address.get("town"),
#                     address.get("municipality"),
#                     address.get("city"),
#                     address.get("suburb"),
#                     address.get("neighbourhood"),
#                     address.get("quarter"),
#                 ]
#                 if value
#             ),
#             None,
#         )

#         place_parts = []
#         if local_place:
#             place_parts.append(local_place)

#         for extra in [
#             address.get("district"),
#             address.get("county"),
#             address.get("state"),
#             address.get("country"),
#         ]:
#             if extra and extra != local_place:
#                 place_parts.append(extra)

#         if place_parts:
#             return ", ".join(place_parts)

#         return data.get("display_name")
#     except Exception as exc:  # noqa: BLE001
#         print(f"⚠️ [geo] Reverse geocode failed for ({latitude}, {longitude}): {exc}")
#         return None


# def create_submission(
#     job_id: str,
#     kind: str,
#     audio_url: Optional[str],
#     geolocation: Optional[dict] = None,
#     status: str = "processing",
#     extra: Optional[dict] = None,
# ) -> None:
#     payload = {
#         "job_id": job_id,
#         "client_name": CLIENT_NAME,
#         "kind": kind,
#         "audio_url": audio_url,
#         "status": status,
#         "stt_raw_response": None,
#         "transcript_text": None,
#         "summary": None,
#         "error": None,
#         "gender": None,
#         "batch_id": None,
#         "created_at": ist_now(),
#         "updated_at": ist_now(),
#     }

#     if extra:
#         payload.update(extra)

#     if geolocation:
#         geolocation = dict(geolocation)
#         place_name = geolocation.get("place_name") or reverse_geocode_place_name(
#             geolocation.get("latitude"), geolocation.get("longitude")
#         )
#         if place_name:
#             geolocation["place_name"] = place_name
#             payload["place_name"] = place_name

#         payload["geolocation"] = geolocation
#         if geolocation.get("latitude") is not None:
#             payload["latitude"] = geolocation["latitude"]
#         if geolocation.get("longitude") is not None:
#             payload["longitude"] = geolocation["longitude"]
#         if geolocation.get("accuracy") is not None:
#             payload["accuracy"] = geolocation["accuracy"]
#         if geolocation.get("timestamp") is not None:
#             payload["geo_timestamp"] = geolocation["timestamp"]

#     submissions.insert_one(payload)


# def update_submission(job_id: str, **fields) -> None:
#     existing = get_submission(job_id) or {}
#     for key in ("geolocation", "latitude", "longitude", "accuracy", "geo_timestamp", "place_name", "source"):
#         if existing.get(key) is not None and key not in fields:
#             fields[key] = existing[key]

#     submissions.update_one(
#         {"job_id": job_id},
#         {"$set": {**fields, "updated_at": ist_now()}},
#     )


# def get_submission(job_id: str) -> Optional[dict]:
#     return submissions.find_one({"job_id": job_id})


# GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
# GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")

# TRANSCRIBE_PROMPT = (
#     "Transcribe the audio file and identify the apparent gender of the speaker "
#     "based only on the voice characteristics in the audio. "
#     "Do not infer gender from the content or words spoken. "
#     "If the speaker's gender cannot be determined with reasonable confidence, "
#     "use Unknown.\n\n"

#     "Use exactly this format:\n"
#     "Transcript: <transcribed text>\n"
#     "Gender: <Male/Female/Unknown>\n\n"

#     "Respond only in this format, with no additional commentary or preamble."
# )


# SUMMARIZE_PROMPT_TEMPLATE = (
#     "Analyze the following customer feedback and provide a concise summary. "
#     "Capture the key point and overall sentiment in 1-2 sentences. "
#     "Also classify the feedback into a relevant category and assign an urgency score.\n\n"

#     "Sentiment: Choose exactly one of: Positive, Negative, or Neutral.\n"

#     "Urgency: Assign a number from 1-5 based on how urgently the issue requires attention:\n"
#     "1 = Very low urgency, informational or minor feedback\n"
#     "2 = Low urgency, can be addressed later\n"
#     "3 = Moderate urgency, should be addressed in a reasonable timeframe\n"
#     "4 = High urgency, requires prompt attention\n"
#     "5 = Critical urgency, requires immediate attention\n"

#     "Category: Choose the category that best represents the main topic of the feedback. "
#     "Examples include Pricing, Quality, Service, Staff, Product, Delivery, Support, "
#     "Technical Issue, Billing, Experience, or Other. "
#     "The category is not limited to these examples; create a more appropriate category "
#     "when necessary.\n\n"

#     "Gender: Use the gender identified during audio transcription. "
#     "Do not infer or modify the gender value.\n\n"

#     "Use exactly this format:\n"
#     "Summary: <1-2 sentence summary>\n"
#     "Sentiment: <Positive/Negative/Neutral>\n"
#     "Urgency: <1-5>\n"
#     "Category: <category>\n"
#     "Gender: <gender>\n\n"

#     "Respond only in this format, with no additional commentary.\n\n"

#     "Detected Gender: {gender}\n\n"
#     "Feedback:\n{transcript}"
# )

# MIME_TYPES = {
#     ".mp3": "audio/mpeg",
#     ".wav": "audio/wav",
#     ".webm": "audio/webm",
#     ".ogg": "audio/ogg",
#     ".flac": "audio/flac",
#     ".aac": "audio/aac",
#     ".m4a": "audio/mp4",
# }

# _client: Optional[genai.Client] = None


# def get_client() -> genai.Client:
#     """Lazily create the Gemini client so a missing key only breaks
#     transcription jobs, not the whole app (e.g. text-only demos still work)."""
#     global _client
#     if _client is None:
#         if not GEMINI_API_KEY:
#             raise RuntimeError(
#                 "GEMINI_API_KEY is not set. Add it to backend/.env (see .env.example)."
#             )
#         _client = genai.Client(api_key=GEMINI_API_KEY)
#     return _client


# def guess_mime_type(filename: str, fallback: str = "audio/webm") -> str:
#     ext = Path(filename).suffix.lower()
#     return MIME_TYPES.get(ext, fallback)


# def _extract_labeled_value(raw_text: str, label: str) -> str:
#     for line in raw_text.splitlines():
#         stripped = line.strip()
#         if not stripped:
#             continue
#         lowered = stripped.lower()
#         if lowered.startswith(f"{label.lower()}:"):
#             return stripped.split(":", 1)[1].strip()
#     return ""


# def transcribe_audio(audio_bytes: bytes, mime_type: str):
#     """Blocking Gemini call. Takes raw audio bytes (pulled from GridFS by the
#     batch runner) rather than a file path, since audio is no longer written
#     to local disk.

#     Returns:
#         (transcript_text, gender, raw_response_dict)
#     """
#     client = get_client()

#     response = client.models.generate_content(
#         model=GEMINI_MODEL,
#         contents=[
#             types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
#             TRANSCRIBE_PROMPT,
#         ],
#     )

#     raw_text = (response.text or "").strip()

#     transcript = _extract_labeled_value(raw_text, "Transcript") or raw_text or ""
#     gender_value = _extract_labeled_value(raw_text, "Gender")
#     gender = "Unknown"
#     if gender_value.lower() in {"male", "female", "unknown"}:
#         gender = gender_value.capitalize()

#     raw_response = response.model_dump(mode="json")

#     return transcript, gender, raw_response


# def summarize_transcript(transcript: str, gender: str) -> str:
#     """Second Gemini call: summarizes the transcript and uses
#     the gender detected during audio transcription."""

#     client = get_client()

#     response = client.models.generate_content(
#         model=GEMINI_MODEL,
#         contents=[
#             SUMMARIZE_PROMPT_TEMPLATE.format(
#                 transcript=transcript,
#                 gender=gender,
#             )
#         ],
#     )

#     return (response.text or "").strip()


# # ---------------------------------------------------------------------------
# # Batch / scheduler pipeline for audio recordings
# # ---------------------------------------------------------------------------


# def is_batch_running() -> bool:
#     return batches.find_one({"status": "running"}) is not None


# def process_recording(doc: dict) -> bool:
#     """Process a single recording within a batch: transcribe, summarize,
#     and update its submission doc. Returns True on success, False on
#     failure — never raises, so one bad recording can't take down the
#     rest of the batch."""

#     job_id = doc["job_id"]
#     try:
#         grid_id = doc.get("grid_id")
#         if not grid_id:
#             raise RuntimeError("Submission has no grid_id — audio was never stored in GridFS.")

#         grid_out = fs.get(ObjectId(grid_id))
#         audio_bytes = grid_out.read()
#         mime_type = doc.get("mime_type") or guess_mime_type(grid_out.filename or "feedback.webm")

#         transcript, gender, raw_response = transcribe_audio(audio_bytes, mime_type)
#         print(f"📝 [job {job_id}] Transcript captured (gender={gender})")

#         summary = summarize_transcript(transcript, gender)
#         print(f"📋 [job {job_id}] Summary generated")

#         update_submission(
#             job_id,
#             status="completed",
#             stt_raw_response=raw_response,
#             transcript_text=transcript,
#             summary=summary,
#             gender=gender,
#         )
#         return True

#     except Exception as exc:  # noqa: BLE001 — surfaced via job status, doesn't abort the batch
#         print(f"❌ [job {job_id}] Failed: {exc}")
#         update_submission(job_id, status="failed", error=str(exc))
#         return False


# def run_batch_cycle():
#     """Scheduler entry point — runs every BATCH_INTERVAL_MINUTES."""

#     if is_batch_running():
#         print("⏳ [batch] A batch is already running — skipping this cycle.")
#         return

#     pending = list(
#         submissions.find({"kind": "audio", "status": "pending"})
#         .sort("created_at", 1)
#         .limit(BATCH_SIZE)
#     )

#     if not pending:
#         print("💤 [batch] No pending recordings — nothing to do.")
#         return

#     batch_id = str(uuid.uuid4())
#     job_ids = [doc["job_id"] for doc in pending]

#     batches.insert_one(
#         {
#             "batch_id": batch_id,
#             "job_ids": job_ids,
#             "status": "running",
#             "total": len(job_ids),
#             "completed_count": 0,
#             "failed_count": 0,
#             "started_at": ist_now(),
#             "completed_at": None,
#         }
#     )

#     submissions.update_many(
#         {"job_id": {"$in": job_ids}},
#         {"$set": {"status": "processing", "batch_id": batch_id, "updated_at": ist_now()}},
#     )

#     print(f"🚀 [batch {batch_id}] Started — processing {len(job_ids)} recording(s).")

#     completed_count = 0
#     failed_count = 0

#     # One by one, per the design — not parallel.
#     for doc in pending:
#         if process_recording(doc):
#             completed_count += 1
#         else:
#             failed_count += 1

#     if failed_count == 0:
#         batch_status = "completed"
#     elif completed_count == 0:
#         batch_status = "failed"
#     else:
#         batch_status = "partial"

#     batches.update_one(
#         {"batch_id": batch_id},
#         {
#             "$set": {
#                 "status": batch_status,
#                 "completed_count": completed_count,
#                 "failed_count": failed_count,
#                 "completed_at": ist_now(),
#             }
#         },
#     )

#     print(
#         f"🏁 [batch {batch_id}] Finished — status={batch_status}, "
#         f"completed={completed_count}, failed={failed_count}"
#     )


# scheduler = BackgroundScheduler(timezone="Asia/Kolkata")


# @app.on_event("startup")
# def start_scheduler():
#     scheduler.add_job(
#         run_batch_cycle,
#         "interval",
#         minutes=BATCH_INTERVAL_MINUTES,
#         id="recording_batch_cycle",
#         replace_existing=True,
#         next_run_time=datetime.now(),  # kick off an immediate check on boot too
#     )
#     scheduler.start()
#     print(f"🕒 [batch] Scheduler started — running every {BATCH_INTERVAL_MINUTES} minute(s).")


# @app.on_event("shutdown")
# def stop_scheduler():
#     scheduler.shutdown(wait=False)


# # ---------------------------------------------------------------------------
# # Request/response models
# # ---------------------------------------------------------------------------


# class JobResponse(BaseModel):
#     job_id: str
#     message: str
#     status: str = "queued"


# class JobStatus(BaseModel):
#     status: str
#     result: Optional[dict] = None


# class GeoLocationPayload(BaseModel):
#     latitude: Optional[float] = None
#     longitude: Optional[float] = None
#     accuracy: Optional[float] = None
#     timestamp: Optional[float] = None
#     source: str = "home_page"
#     place_name: Optional[str] = None


# def save_geolocation(payload: GeoLocationPayload):
#     place_name = payload.place_name or reverse_geocode_place_name(payload.latitude, payload.longitude)
#     print(
#         "\n📍 [geo] Received location: "
#         f"source={payload.source}, "
#         f"latitude={payload.latitude}, "
#         f"longitude={payload.longitude}, "
#         f"accuracy={payload.accuracy}, "
#         f"timestamp={payload.timestamp}, "
#         f"place_name={place_name}\n"
#     )
#     if place_name:
#         print(f"📍 [geo] Place: {place_name}")

#     location_data = {
#         "source": payload.source,
#         "latitude": payload.latitude,
#         "longitude": payload.longitude,
#         "accuracy": payload.accuracy,
#         "timestamp": payload.timestamp,
#         "place_name": place_name,
#         "created_at": ist_now(),
#     }
#     if payload.latitude is not None and payload.longitude is not None:
#         location_data["coordinates"] = {
#             "type": "Point",
#             "coordinates": [payload.longitude, payload.latitude],
#         }
#     visitor_locations.insert_one(location_data)
#     return location_data


# def process_text_job(job_id: str, text: str):
#     try:
#         summary = "Thanks — your feedback has been received and routed to the team."
#         existing = get_submission(job_id) or {}
#         place_name = existing.get("place_name") or existing.get("geolocation", {}).get("place_name")
#         if place_name:
#             print(f"✅ [job {job_id}] Completed place: {place_name}")
#         update_submission(
#             job_id,
#             status="completed",
#             transcript_text=text,
#             summary=summary,
#             gender=None,
#         )
#     except Exception as exc:  # noqa: BLE001
#         existing = get_submission(job_id) or {}
#         place_name = existing.get("place_name") or existing.get("geolocation", {}).get("place_name")
#         if place_name:
#             print(f"❌ [job {job_id}] Failed place: {place_name}")
#         update_submission(
#             job_id,
#             status="failed",
#             error=str(exc)
#         )


# # ---------------------------------------------------------------------------
# # Routes
# # ---------------------------------------------------------------------------


# @app.post("/api/geo")
# async def store_geolocation(payload: GeoLocationPayload = Body(...)):
#     save_geolocation(payload)
#     return {"message": "Geolocation stored successfully"}


# @app.post("/api/upload", response_model=JobResponse)
# async def upload_feedback(
#     background_tasks: BackgroundTasks,
#     file: Optional[UploadFile] = File(default=None),
#     text: Optional[str] = Form(default=None),
#     latitude: Optional[float] = Form(default=None),
#     longitude: Optional[float] = Form(default=None),
#     accuracy: Optional[float] = Form(default=None),
#     geo_timestamp: Optional[float] = Form(default=None),
#     source: Optional[str] = Form(default="feedback_submit"),
# ):
#     job_id = str(uuid.uuid4())
#     geolocation = None
#     if latitude is not None or longitude is not None or accuracy is not None:
#         geolocation = {
#             "latitude": latitude,
#             "longitude": longitude,
#             "accuracy": accuracy,
#             "timestamp": geo_timestamp,
#             "source": source,
#         }

#     if file is not None:
#         mime_type = file.content_type or guess_mime_type(file.filename or "feedback.webm")
#         file_bytes = await file.read()

#         grid_id = fs.put(
#             file_bytes,
#             filename=file.filename or f"{job_id}.webm",
#             content_type=mime_type,
#             job_id=job_id,
#         )
#         audio_url = f"gridfs://{grid_id}"

#         create_submission(
#             job_id,
#             kind="audio",
#             audio_url=audio_url,
#             geolocation=geolocation,
#             status="pending",
#             extra={"grid_id": str(grid_id), "mime_type": mime_type},
#         )
#         update_submission(
#             job_id,
#             status="pending",
#             transcript_text="Audio recorded successfully.",
#             summary="Thanks — your feedback has been received and queued for processing.",
#             gender=None,
#         )
#         return {"job_id": job_id, "message": "Feedback received successfully.", "status": "queued"}

#     elif text is not None and text.strip():
#         create_submission(
#             job_id,
#             kind="text",
#             audio_url=None,
#             geolocation=geolocation,
#             status="pending",
#         )
#         update_submission(
#             job_id,
#             status="pending",
#             transcript_text=text.strip(),
#             summary="Thanks — your feedback has been received and queued for processing.",
#             gender=None,
#         )
#         return {"job_id": job_id, "message": "Feedback received successfully.", "status": "queued"}

#     else:
#         create_submission(job_id, kind="unknown", audio_url=None, geolocation=geolocation, status="failed")
#         update_submission(job_id, status="failed", error="No audio file or text was provided.")
#         return {"job_id": job_id, "message": "No audio file or text was provided.", "status": "failed"}


# @app.get("/api/job/{job_id}", response_model=JobStatus)

# async def get_job(job_id: str):
#     submission = get_submission(job_id)
#     if submission is None:
#         return {"status": "failed", "result": {"error": "Job not found"}}

#     if submission["status"] == "failed":
#         result = {"error": submission.get("error") or "Processing failed."}
#     elif submission["status"] == "completed":
#         result = {
#             "kind": submission.get("kind"),
#             "transcript": submission.get("transcript_text"),
#             "summary": submission.get("summary"),
#         }
#     else:
#         result = None

#     return {"status": submission["status"], "result": result}


# # ---------------------------------------------------------------------------
# # Dashboard routes
# #
# # Both read-only, scoped to CLIENT_NAME (same field the
# # `client_name + created_at` index was already built for — see handover.md
# # §9). No auth yet, matching the rest of the API.
# # ---------------------------------------------------------------------------

# TREND_DAYS = 14


# @app.get("/api/dashboard/stats")
# async def dashboard_stats():
#     match_client = {"$match": {"client_name": CLIENT_NAME}}

#     status_counts = {
#         doc["_id"]: doc["count"]
#         for doc in submissions.aggregate(
#             [match_client, {"$group": {"_id": "$status", "count": {"$sum": 1}}}]
#         )
#     }

#     kind_counts = {
#         doc["_id"]: doc["count"]
#         for doc in submissions.aggregate(
#             [match_client, {"$group": {"_id": "$kind", "count": {"$sum": 1}}}]
#         )
#     }

#     # Submissions per day, last TREND_DAYS days (UTC calendar days, zero-filled).
#     since = datetime.now(timezone.utc) - timedelta(days=TREND_DAYS - 1)
#     trend_docs = list(
#         submissions.aggregate(
#             [
#                 {"$match": {"client_name": CLIENT_NAME, "created_at": {"$gte": since}}},
#                 {
#                     "$group": {
#                         "_id": {"$dateToString": {"format": "%Y-%m-%d", "date": "$created_at"}},
#                         "count": {"$sum": 1},
#                     }
#                 },
#             ]
#         )
#     )
#     trend_by_day = {doc["_id"]: doc["count"] for doc in trend_docs}

#     trend = []
#     for i in range(TREND_DAYS):
#         day = (since + timedelta(days=i)).strftime("%Y-%m-%d")
#         trend.append({"date": day, "count": trend_by_day.get(day, 0)})

#     total = sum(status_counts.values())

#     return {
#         "total": total,
#         "pending": status_counts.get("pending", 0),
#         "completed": status_counts.get("completed", 0),
#         "processing": status_counts.get("processing", 0),
#         "failed": status_counts.get("failed", 0),
#         "audio_count": kind_counts.get("audio", 0),
#         "text_count": kind_counts.get("text", 0),
#         "trend": trend,
#     }


# @app.get("/api/dashboard/submissions")
# async def dashboard_submissions(
#     page: int = Query(default=1, ge=1),
#     page_size: int = Query(default=10, ge=1, le=100),
#     status: Optional[str] = Query(default=None),
#     kind: Optional[str] = Query(default=None),
#     date_from: Optional[str] = Query(default=None, description="YYYY-MM-DD, inclusive"),
#     date_to: Optional[str] = Query(default=None, description="YYYY-MM-DD, inclusive"),
# ):
#     query: dict = {"client_name": CLIENT_NAME}
#     if status and status != "all":
#         query["status"] = status
#     if kind and kind != "all":
#         query["kind"] = kind

#     created_at_filter = {}
#     if date_from:
#         created_at_filter["$gte"] = parse_report_datetime(date_from)
#     if date_to:
#         created_at_filter["$lte"] = parse_report_datetime(date_to, end_of_day=True)
#     if created_at_filter:
#         query["created_at"] = created_at_filter

#     total = submissions.count_documents(query)

#     cursor = (
#         submissions.find(query)
#         .sort("created_at", -1)
#         .skip((page - 1) * page_size)
#         .limit(page_size)
#     )

#     items = [
#         {
#             "job_id": doc.get("job_id"),
#             "kind": doc.get("kind"),
#             "audio_url": (
#                 f"/api/dashboard/audio/{doc.get('job_id')}"
#                 if doc.get("kind") == "audio" and doc.get("grid_id")
#                 else None
#             ),
#             "status": doc.get("status"),
#             "batch_id": doc.get("batch_id"),
#             "transcript_text": doc.get("transcript_text"),
#             "summary": doc.get("summary"),
#             "error": doc.get("error"),
#             "latitude": doc.get("latitude"),
#             "longitude": doc.get("longitude"),
#             "accuracy": doc.get("accuracy"),
#             "place_name": doc.get("place_name"),
#             "created_at": (
#                 doc.get("created_at").astimezone(IST).isoformat()
#                 if doc.get("created_at")
#                 else None
#                 ),
#         }
#         for doc in cursor
#     ]

#     return {"items": items, "total": total, "page": page, "page_size": page_size}


# _RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


# @app.get("/api/dashboard/audio/{job_id}")
# async def dashboard_audio(job_id: str, request: Request):
#     """Streams a submission's audio straight out of GridFS.

#     Supports HTTP Range requests so an <audio> element in the browser can
#     seek/scrub instead of only playing from the start. Scoped to audio jobs
#     that actually have a grid_id — text jobs and pending/unstored audio
#     both 404.
#     """
#     submission = get_submission(job_id)
#     if submission is None:
#         raise HTTPException(status_code=404, detail="Job not found")

#     grid_id = submission.get("grid_id")
#     if submission.get("kind") != "audio" or not grid_id:
#         raise HTTPException(status_code=404, detail="No audio attached to this job")

#     try:
#         grid_out = fs.get(ObjectId(grid_id))
#     except gridfs.errors.NoFile:
#         raise HTTPException(status_code=404, detail="Audio file missing from storage")

#     file_length = grid_out.length
#     content_type = submission.get("mime_type") or grid_out.content_type or "audio/webm"

#     range_header = request.headers.get("range")
#     start, end = 0, file_length - 1
#     status_code = 200

#     if range_header:
#         match = _RANGE_RE.match(range_header)
#         if match:
#             if match.group(1):
#                 start = int(match.group(1))
#             if match.group(2):
#                 end = int(match.group(2))
#             end = min(end, file_length - 1)
#             if start > end:
#                 raise HTTPException(status_code=416, detail="Invalid range")
#             status_code = 206

#     grid_out.seek(start)
#     remaining = end - start + 1

#     def iterfile():
#         chunk_size = 1024 * 1024
#         left = remaining
#         while left > 0:
#             chunk = grid_out.read(min(chunk_size, left))
#             if not chunk:
#                 break
#             left -= len(chunk)
#             yield chunk

#     headers = {"Accept-Ranges": "bytes", "Content-Length": str(remaining)}
#     if range_header:
#         headers["Content-Range"] = f"bytes {start}-{end}/{file_length}"

#     return StreamingResponse(
#         iterfile(), status_code=status_code, media_type=content_type, headers=headers
#     )


# @app.get("/api/dashboard/batches")
# async def dashboard_batches(
#     page: int = Query(default=1, ge=1),
#     page_size: int = Query(default=20, ge=1, le=100),
# ):
#     total = batches.count_documents({})
#     cursor = (
#         batches.find({})
#         .sort("started_at", -1)
#         .skip((page - 1) * page_size)
#         .limit(page_size)
#     )

#     items = [
#         {
#             "batch_id": doc.get("batch_id"),
#             "status": doc.get("status"),
#             "total": doc.get("total"),
#             "completed_count": doc.get("completed_count"),
#             "failed_count": doc.get("failed_count"),
#             "started_at": (
#                 doc.get("started_at").astimezone(IST).isoformat()
#                 if doc.get("started_at")
#                 else None
#             ),
#             "completed_at": (
#                 doc.get("completed_at").astimezone(IST).isoformat()
#                 if doc.get("completed_at")
#                 else None
#             ),
#         }
#         for doc in cursor
#     ]

#     return {"items": items, "total": total, "page": page, "page_size": page_size}


# # ---------------------------------------------------------------------------
# # PDF report generation — see report.py; main.py just calls it.
# # ---------------------------------------------------------------------------


# @app.get("/api/dashboard/report")
# async def dashboard_report(
#     date_from: Optional[str] = Query(default=None, description="YYYY-MM-DD, inclusive"),
#     date_to: Optional[str] = Query(default=None, description="YYYY-MM-DD, inclusive"),
# ):
#     pdf_bytes = build_report_pdf(submissions, CLIENT_NAME, date_from, date_to)
#     bits = [b for b in (date_from, date_to) if b]
#     filename = "kural-feedback-report" + (f"_{'_to_'.join(bits)}" if bits else "") + ".pdf"
#     return StreamingResponse(
#         BytesIO(pdf_bytes),
#         media_type="application/pdf",
#         headers={"Content-Disposition": f'attachment; filename="{filename}"'},
#     )


# @app.get("/api/health")
# async def health():
#     try:
#         mongo_client.admin.command("ping")
#         mongo_status = "connected"
#     except Exception as exc:  # noqa: BLE001
#         mongo_status = f"unreachable ({exc})"

#     return {
#         "status": "ok",
#         "service": "Kural 1-Way API",
#         "gemini_api_key": "loaded" if GEMINI_API_KEY else "missing",
#         "model": GEMINI_MODEL,
#         "mongodb": mongo_status,
#         "batch_running": is_batch_running(),
#     }


"""
Kural 1-Way — backend.

Implements the upload / job-polling contract the frontend expects,
performs real speech-to-text transcription + summarization via the
Gemini API (google-genai SDK), and persists every submission to MongoDB.

  POST /api/upload              -> accepts audio (multipart) or typed text, returns a job_id
  GET  /api/job/{job_id}        -> returns job status; "completed" once processing finishes
  GET  /api/dashboard/stats     -> overview counts + submissions-per-day trend
  GET  /api/dashboard/submissions -> paginated/filterable submissions table

Batch/scheduler design (audio AND text):
  Submission arrives -> stored (audio in GridFS, text inline) -> submission doc
  created with status="pending" -> /api/upload returns job_id right away
  (frontend contract unchanged).

  A background scheduler (APScheduler) runs every BATCH_INTERVAL_MINUTES.
  On each tick:
    - if a batch is already "running", skip this tick (lock)
    - otherwise pick the oldest BATCH_SIZE "pending" submissions, of
      EITHER kind ("audio" or "text")
    - create a batch doc, mark those submissions "processing"
    - process them one by one:
        * audio -> pull bytes from GridFS -> transcribe -> save transcript
          -> summarize -> save summary -> mark "completed" (or "failed")
        * text  -> transcript is already the typed text -> summarize ->
          save summary -> mark "completed" (or "failed")
      A failure on one item never aborts the rest of the batch.
    - mark the batch "completed" (all ok), "partial" (some failed), or
      "failed" (all failed)

Nothing completes synchronously anymore — both audio and text wait for
the next batch tick, which keeps the two pipelines consistent and makes
sure every submission actually gets a real, model-generated summary.
"""

import os
import uuid
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Optional

from apscheduler.schedulers.background import BackgroundScheduler
from bson import ObjectId
from dotenv import load_dotenv
from fastapi import BackgroundTasks, Body, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from google import genai
from google.genai import types
from pydantic import BaseModel
from pymongo import MongoClient
from pymongo.collection import Collection
import certifi
import requests
import gridfs

from report import build_report_pdf, parse_report_datetime

load_dotenv()

app = FastAPI(title="Kural 1-Way API")

# Allow the local Vite dev server (and any origin, for demo simplicity) to call this API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

UPLOAD_DIR = Path(__file__).parent / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

# Hardcoded for now — will come from an auth/session/client-lookup once
# this product supports more than one client.
CLIENT_NAME = "Pothys"

# Batch/scheduler tuning — matches the "5 recordings every 5 minutes" design.
BATCH_SIZE = 5
BATCH_INTERVAL_MINUTES = 1

# ---------------------------------------------------------------------------
# MongoDB
# ---------------------------------------------------------------------------

MONGODB_URI = os.getenv(
    "MONGODB_URI",
    "mongodb+srv://rbrightsingh_db_user:ilDuIl0FR0075hcA@cluster0.jviyzvf.mongodb.net/?appName=Cluster0",
)
MONGODB_DB_NAME = os.getenv("MONGODB_DB_NAME", "kural_oneway")

mongo_client = MongoClient(MONGODB_URI, tlsCAFile=certifi.where())
db = mongo_client[MONGODB_DB_NAME]
submissions: Collection = db["feedback_submissions"]
visitor_locations: Collection = db["visitor_locations"]
batches: Collection = db["recording_batches"]
fs = gridfs.GridFS(db, collection="audio_files")  # audio blobs live in audio_files.files / audio_files.chunks


@app.on_event("startup")
def ensure_indexes():
    submissions.create_index("job_id", unique=True)
    submissions.create_index([("client_name", 1), ("created_at", -1)])
    submissions.create_index([("kind", 1), ("status", 1), ("created_at", 1)])
    visitor_locations.create_index([("created_at", -1)])
    batches.create_index("batch_id", unique=True)
    batches.create_index("status")

IST = timezone(timedelta(hours=5, minutes=30))
def ist_now() -> datetime:
    return datetime.now(IST)


def reverse_geocode_place_name(latitude: Optional[float], longitude: Optional[float]) -> Optional[str]:
    if latitude is None or longitude is None:
        return None

    try:
        response = requests.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={
                "lat": latitude,
                "lon": longitude,
                "format": "jsonv2",
                "addressdetails": 1,
            },
            headers={"User-Agent": "KuralOneWay/1.0"},
            timeout=10,
        )
        response.raise_for_status()
        data = response.json()
        address = data.get("address") or {}

        local_place = next(
            (
                value
                for value in [
                    address.get("village"),
                    address.get("hamlet"),
                    address.get("locality"),
                    address.get("town"),
                    address.get("municipality"),
                    address.get("city"),
                    address.get("suburb"),
                    address.get("neighbourhood"),
                    address.get("quarter"),
                ]
                if value
            ),
            None,
        )

        place_parts = []
        if local_place:
            place_parts.append(local_place)

        for extra in [
            address.get("district"),
            address.get("county"),
            address.get("state"),
            address.get("country"),
        ]:
            if extra and extra != local_place:
                place_parts.append(extra)

        if place_parts:
            return ", ".join(place_parts)

        return data.get("display_name")
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ [geo] Reverse geocode failed for ({latitude}, {longitude}): {exc}")
        return None


def create_submission(
    job_id: str,
    kind: str,
    audio_url: Optional[str],
    geolocation: Optional[dict] = None,
    status: str = "processing",
    extra: Optional[dict] = None,
) -> None:
    payload = {
        "job_id": job_id,
        "client_name": CLIENT_NAME,
        "kind": kind,
        "audio_url": audio_url,
        "status": status,
        "stt_raw_response": None,
        "transcript_text": None,
        "summary": None,
        "error": None,
        "gender": None,
        "batch_id": None,
        "created_at": ist_now(),
        "updated_at": ist_now(),
    }

    if extra:
        payload.update(extra)

    if geolocation:
        geolocation = dict(geolocation)
        place_name = geolocation.get("place_name") or reverse_geocode_place_name(
            geolocation.get("latitude"), geolocation.get("longitude")
        )
        # In practice this can be missing because:
        # - some users share location and some do not
        # - some devices give coordinates; some give only rough or missing values
        # - reverse geocoding is not always reliable in rural/remote areas
        # - OpenStreetMap can occasionally fail or rate-limit requests
        # The DB stores place_name only when it is available.
        if place_name:
            geolocation["place_name"] = place_name
            payload["place_name"] = place_name

        payload["geolocation"] = geolocation
        if geolocation.get("latitude") is not None:
            payload["latitude"] = geolocation["latitude"]
        if geolocation.get("longitude") is not None:
            payload["longitude"] = geolocation["longitude"]
        if geolocation.get("accuracy") is not None:
            payload["accuracy"] = geolocation["accuracy"]
        if geolocation.get("timestamp") is not None:
            payload["geo_timestamp"] = geolocation["timestamp"]

    submissions.insert_one(payload)


def update_submission(job_id: str, **fields) -> None:
    existing = get_submission(job_id) or {}
    for key in ("geolocation", "latitude", "longitude", "accuracy", "geo_timestamp", "place_name", "source"):
        if existing.get(key) is not None and key not in fields:
            fields[key] = existing[key]

    submissions.update_one(
        {"job_id": job_id},
        {"$set": {**fields, "updated_at": ist_now()}},
    )


def get_submission(job_id: str) -> Optional[dict]:
    return submissions.find_one({"job_id": job_id})


GEMINI_API_KEY =""
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")

TRANSCRIBE_PROMPT = (
    "Transcribe the audio file and identify the apparent gender of the speaker "
    "based only on the voice characteristics in the audio. "
    "Do not infer gender from the content or words spoken. "
    "If the speaker's gender cannot be determined with reasonable confidence, "
    "use Unknown.\n\n"

    "Use exactly this format:\n"
    "Transcript: <transcribed text>\n"
    "Gender: <Male/Female/Unknown>\n\n"

    "Respond only in this format, with no additional commentary or preamble."
)


SUMMARIZE_PROMPT_TEMPLATE = (
    "Analyze the following customer feedback and provide a concise summary. "
    "Capture the key point and overall sentiment in 1-2 sentences. "
    "Also classify the feedback into a relevant category and assign an urgency score.\n\n"

    "Sentiment: Choose exactly one of: Positive, Negative, or Neutral.\n"

    "Urgency: Assign a number from 1-5 based on how urgently the issue requires attention:\n"
    "1 = Very low urgency, informational or minor feedback\n"
    "2 = Low urgency, can be addressed later\n"
    "3 = Moderate urgency, should be addressed in a reasonable timeframe\n"
    "4 = High urgency, requires prompt attention\n"
    "5 = Critical urgency, requires immediate attention\n"

    "Category: Choose the category that best represents the main topic of the feedback. "
    "Examples include Pricing, Quality, Service, Staff, Product, Delivery, Support, "
    "Technical Issue, Billing, Experience, or Other. "
    "The category is not limited to these examples; create a more appropriate category "
    "when necessary.\n\n"

    "Gender: Use the gender identified during audio transcription, if provided. "
    "If no gender is available (e.g. this is typed text feedback, not audio), "
    "omit the Gender line entirely rather than guessing.\n\n"

    "Use exactly this format:\n"
    "Summary: <1-2 sentence summary>\n"
    "Sentiment: <Positive/Negative/Neutral>\n"
    "Urgency: <1-5>\n"
    "Category: <category>\n"
    "Gender: <gender, or omit this line if not available>\n\n"

    "Respond only in this format, with no additional commentary.\n\n"

    "Detected Gender: {gender}\n\n"
    "Feedback:\n{transcript}"
)

MIME_TYPES = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".m4a": "audio/mp4",
}

_client: Optional[genai.Client] = None


def get_client() -> genai.Client:
    """Lazily create the Gemini client so a missing key only breaks
    transcription/summarization jobs, not the whole app."""
    global _client
    if _client is None:
        if not GEMINI_API_KEY:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Add it to backend/.env (see .env.example)."
            )
        _client = genai.Client(api_key=GEMINI_API_KEY)
    return _client


def guess_mime_type(filename: str, fallback: str = "audio/webm") -> str:
    ext = Path(filename).suffix.lower()
    return MIME_TYPES.get(ext, fallback)


def _extract_labeled_value(raw_text: str, label: str) -> str:
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lowered = stripped.lower()
        if lowered.startswith(f"{label.lower()}:"):
            return stripped.split(":", 1)[1].strip()
    return ""


def transcribe_audio(audio_bytes: bytes, mime_type: str):
    """Blocking Gemini call. Takes raw audio bytes (pulled from GridFS by the
    batch runner) rather than a file path, since audio is no longer written
    to local disk.

    Returns:
        (transcript_text, gender, raw_response_dict)
    """
    client = get_client()

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=[
            types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
            TRANSCRIBE_PROMPT,
        ],
    )

    raw_text = (response.text or "").strip()

    transcript = _extract_labeled_value(raw_text, "Transcript") or raw_text or ""
    gender_value = _extract_labeled_value(raw_text, "Gender")
    gender = "Unknown"
    if gender_value.lower() in {"male", "female", "unknown"}:
        gender = gender_value.capitalize()

    raw_response = response.model_dump(mode="json")

    return transcript, gender, raw_response


def summarize_transcript(transcript: str, gender: Optional[str]) -> str:
    """Second Gemini call: summarizes the transcript. `gender` is the value
    detected during audio transcription; pass None for text submissions
    where there is no voice to infer gender from."""

    client = get_client()

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=[
            SUMMARIZE_PROMPT_TEMPLATE.format(
                transcript=transcript,
                gender=gender or "Not applicable (text submission)",
            )
        ],
    )

    return (response.text or "").strip()


# ---------------------------------------------------------------------------
# Batch / scheduler pipeline — handles BOTH audio and text submissions
# ---------------------------------------------------------------------------


def is_batch_running() -> bool:
    return batches.find_one({"status": "running"}) is not None


def process_recording(doc: dict) -> bool:
    """Process a single pending AUDIO submission within a batch:
    transcribe, summarize, and update its submission doc. Returns True on
    success, False on failure — never raises, so one bad recording can't
    take down the rest of the batch."""

    job_id = doc["job_id"]
    try:
        grid_id = doc.get("grid_id")
        if not grid_id:
            raise RuntimeError("Submission has no grid_id — audio was never stored in GridFS.")

        grid_out = fs.get(ObjectId(grid_id))
        audio_bytes = grid_out.read()
        mime_type = doc.get("mime_type") or guess_mime_type(grid_out.filename or "feedback.webm")

        transcript, gender, raw_response = transcribe_audio(audio_bytes, mime_type)
        print(f"📝 [job {job_id}] Transcript captured (gender={gender})")

        summary = summarize_transcript(transcript, gender)
        print(f"📋 [job {job_id}] Summary generated")

        update_submission(
            job_id,
            status="completed",
            stt_raw_response=raw_response,
            transcript_text=transcript,
            summary=summary,
            gender=gender,
        )
        return True

    except Exception as exc:  # noqa: BLE001 — surfaced via job status, doesn't abort the batch
        print(f"❌ [job {job_id}] Failed: {exc}")
        update_submission(job_id, status="failed", error=str(exc))
        return False


def process_text_recording(doc: dict) -> bool:
    """Process a single pending TEXT submission within a batch. There's
    nothing to transcribe — transcript_text already holds the typed
    feedback — so this just runs it through the same summarization model
    used for audio. Never raises, mirrors process_recording."""

    job_id = doc["job_id"]
    try:
        transcript = (doc.get("transcript_text") or "").strip()
        if not transcript:
            raise RuntimeError("Text submission has no transcript_text to summarize.")

        summary = summarize_transcript(transcript, gender=None)
        print(f"📋 [job {job_id}] Summary generated (text)")

        update_submission(
            job_id,
            status="completed",
            transcript_text=transcript,
            summary=summary,
        )
        return True

    except Exception as exc:  # noqa: BLE001
        print(f"❌ [job {job_id}] Failed: {exc}")
        update_submission(job_id, status="failed", error=str(exc))
        return False


def process_submission(doc: dict) -> bool:
    """Dispatch a single pending submission to the right processor based
    on its kind."""
    if doc.get("kind") == "audio":
        return process_recording(doc)
    elif doc.get("kind") == "text":
        return process_text_recording(doc)
    else:
        # Unknown kind — nothing sensible to process; fail it explicitly
        # rather than leaving it stuck in "processing" forever.
        job_id = doc["job_id"]
        print(f"❌ [job {job_id}] Unknown submission kind: {doc.get('kind')!r}")
        update_submission(job_id, status="failed", error=f"Unknown submission kind: {doc.get('kind')!r}")
        return False


def run_batch_cycle():
    """Scheduler entry point — runs every BATCH_INTERVAL_MINUTES. Picks up
    pending AUDIO and TEXT submissions together, oldest first."""

    if is_batch_running():
        print("⏳ [batch] A batch is already running — skipping this cycle.")
        return

    pending = list(
        submissions.find({"kind": {"$in": ["audio", "text"]}, "status": "pending"})
        .sort("created_at", 1)
        .limit(BATCH_SIZE)
    )

    if not pending:
        print("💤 [batch] No pending submissions — nothing to do.")
        return

    batch_id = str(uuid.uuid4())
    job_ids = [doc["job_id"] for doc in pending]

    batches.insert_one(
        {
            "batch_id": batch_id,
            "job_ids": job_ids,
            "status": "running",
            "total": len(job_ids),
            "completed_count": 0,
            "failed_count": 0,
            "started_at": ist_now(),
            "completed_at": None,
        }
    )

    submissions.update_many(
        {"job_id": {"$in": job_ids}},
        {"$set": {"status": "processing", "batch_id": batch_id, "updated_at": ist_now()}},
    )

    print(f"🚀 [batch {batch_id}] Started — processing {len(job_ids)} submission(s).")

    completed_count = 0
    failed_count = 0

    # One by one, per the design — not parallel.
    for doc in pending:
        if process_submission(doc):
            completed_count += 1
        else:
            failed_count += 1

    if failed_count == 0:
        batch_status = "completed"
    elif completed_count == 0:
        batch_status = "failed"
    else:
        batch_status = "partial"

    batches.update_one(
        {"batch_id": batch_id},
        {
            "$set": {
                "status": batch_status,
                "completed_count": completed_count,
                "failed_count": failed_count,
                "completed_at": ist_now(),
            }
        },
    )

    print(
        f"🏁 [batch {batch_id}] Finished — status={batch_status}, "
        f"completed={completed_count}, failed={failed_count}"
    )


scheduler = BackgroundScheduler(timezone="Asia/Kolkata")


@app.on_event("startup")
def start_scheduler():
    scheduler.add_job(
        run_batch_cycle,
        "interval",
        minutes=BATCH_INTERVAL_MINUTES,
        id="recording_batch_cycle",
        replace_existing=True,
        next_run_time=datetime.now(),  # kick off an immediate check on boot too
    )
    scheduler.start()
    print(f"🕒 [batch] Scheduler started — running every {BATCH_INTERVAL_MINUTES} minute(s).")


@app.on_event("shutdown")
def stop_scheduler():
    scheduler.shutdown(wait=False)


# ---------------------------------------------------------------------------
# Request/response models
# ---------------------------------------------------------------------------


class JobResponse(BaseModel):
    job_id: str
    message: str
    status: str = "queued"


class JobStatus(BaseModel):
    status: str
    result: Optional[dict] = None


class GeoLocationPayload(BaseModel):
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    accuracy: Optional[float] = None
    timestamp: Optional[float] = None
    source: str = "home_page"
    place_name: Optional[str] = None


def save_geolocation(payload: GeoLocationPayload):
    place_name = payload.place_name or reverse_geocode_place_name(payload.latitude, payload.longitude)
    print(
        "\n📍 [geo] Received location: "
        f"source={payload.source}, "
        f"latitude={payload.latitude}, "
        f"longitude={payload.longitude}, "
        f"accuracy={payload.accuracy}, "
        f"timestamp={payload.timestamp}, "
        f"place_name={place_name}\n"
    )
    if place_name:
        print(f"📍 [geo] Place: {place_name}")

    location_data = {
        "source": payload.source,
        "latitude": payload.latitude,
        "longitude": payload.longitude,
        "accuracy": payload.accuracy,
        "timestamp": payload.timestamp,
        "place_name": place_name,
        "created_at": ist_now(),
    }
    if payload.latitude is not None and payload.longitude is not None:
        location_data["coordinates"] = {
            "type": "Point",
            "coordinates": [payload.longitude, payload.latitude],
        }
    visitor_locations.insert_one(location_data)
    return location_data


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.post("/api/geo")
async def store_geolocation(payload: GeoLocationPayload = Body(...)):
    save_geolocation(payload)
    return {"message": "Geolocation stored successfully"}


@app.post("/api/upload", response_model=JobResponse)
async def upload_feedback(
    background_tasks: BackgroundTasks,
    file: Optional[UploadFile] = File(default=None),
    text: Optional[str] = Form(default=None),
    latitude: Optional[float] = Form(default=None),
    longitude: Optional[float] = Form(default=None),
    accuracy: Optional[float] = Form(default=None),
    geo_timestamp: Optional[float] = Form(default=None),
    source: Optional[str] = Form(default="feedback_submit"),
):
    job_id = str(uuid.uuid4())
    geolocation = None
    if latitude is not None or longitude is not None or accuracy is not None:
        geolocation = {
            "latitude": latitude,
            "longitude": longitude,
            "accuracy": accuracy,
            "timestamp": geo_timestamp,
            "source": source,
        }

    if file is not None:
        mime_type = file.content_type or guess_mime_type(file.filename or "feedback.webm")
        file_bytes = await file.read()

        grid_id = fs.put(
            file_bytes,
            filename=file.filename or f"{job_id}.webm",
            content_type=mime_type,
            job_id=job_id,
        )
        audio_url = f"gridfs://{grid_id}"

        create_submission(
            job_id,
            kind="audio",
            audio_url=audio_url,
            geolocation=geolocation,
            status="pending",
            extra={"grid_id": str(grid_id), "mime_type": mime_type},
        )
        update_submission(
            job_id,
            status="pending",
            transcript_text="Audio recorded successfully.",
            summary="Thanks — your feedback has been received and queued for processing.",
            gender=None,
        )
        return {"job_id": job_id, "message": "Feedback received successfully.", "status": "queued"}

    elif text is not None and text.strip():
        create_submission(
            job_id,
            kind="text",
            audio_url=None,
            geolocation=geolocation,
            status="pending",
        )
        update_submission(
            job_id,
            status="pending",
            transcript_text=text.strip(),
            summary="Thanks — your feedback has been received and queued for processing.",
            gender=None,
        )
        # No BackgroundTask here on purpose — text now waits for the next
        # batch cycle (run_batch_cycle -> process_text_recording), same as
        # audio, so both pipelines produce a real Gemini-generated summary.
        return {"job_id": job_id, "message": "Feedback received successfully.", "status": "queued"}

    else:
        create_submission(job_id, kind="unknown", audio_url=None, geolocation=geolocation, status="failed")
        update_submission(job_id, status="failed", error="No audio file or text was provided.")
        return {"job_id": job_id, "message": "No audio file or text was provided.", "status": "failed"}


@app.get("/api/job/{job_id}", response_model=JobStatus)
async def get_job(job_id: str):
    submission = get_submission(job_id)
    if submission is None:
        return {"status": "failed", "result": {"error": "Job not found"}}

    if submission["status"] == "failed":
        result = {"error": submission.get("error") or "Processing failed."}
    elif submission["status"] == "completed":
        result = {
            "kind": submission.get("kind"),
            "transcript": submission.get("transcript_text"),
            "summary": submission.get("summary"),
        }
    else:
        result = None

    return {"status": submission["status"], "result": result}


@app.get("/api/audio/{job_id}")
async def get_submission_audio(job_id: str):
    submission = submissions.find_one({"job_id": job_id, "client_name": CLIENT_NAME})
    if submission is None or submission.get("kind") != "audio":
        raise HTTPException(status_code=404, detail="Audio submission not found.")

    grid_id = submission.get("grid_id")
    if not grid_id:
        raise HTTPException(status_code=404, detail="Audio file not found.")

    try:
        grid_out = fs.get(ObjectId(grid_id))
    except (ValueError, TypeError, gridfs.errors.NoFile):
        raise HTTPException(status_code=404, detail="Audio file not found.") from None

    def iter_audio():
        try:
            while chunk := grid_out.read(1024 * 1024):
                yield chunk
        finally:
            grid_out.close()

    return StreamingResponse(
        iter_audio(),
        media_type=submission.get("mime_type") or "application/octet-stream",
        headers={"Content-Length": str(grid_out.length)},
    )


# ---------------------------------------------------------------------------
# Dashboard routes
#
# Both read-only, scoped to CLIENT_NAME (same field the
# `client_name + created_at` index was already built for — see handover.md
# §9). No auth yet, matching the rest of the API.
# ---------------------------------------------------------------------------

TREND_DAYS = 14


@app.get("/api/dashboard/stats")
async def dashboard_stats():
    match_client = {"$match": {"client_name": CLIENT_NAME}}

    status_counts = {
        doc["_id"]: doc["count"]
        for doc in submissions.aggregate(
            [match_client, {"$group": {"_id": "$status", "count": {"$sum": 1}}}]
        )
    }

    kind_counts = {
        doc["_id"]: doc["count"]
        for doc in submissions.aggregate(
            [match_client, {"$group": {"_id": "$kind", "count": {"$sum": 1}}}]
        )
    }

    # Submissions per day, last TREND_DAYS days (UTC calendar days, zero-filled).
    since = datetime.now(timezone.utc) - timedelta(days=TREND_DAYS - 1)
    trend_docs = list(
        submissions.aggregate(
            [
                {"$match": {"client_name": CLIENT_NAME, "created_at": {"$gte": since}}},
                {
                    "$group": {
                        "_id": {"$dateToString": {"format": "%Y-%m-%d", "date": "$created_at"}},
                        "count": {"$sum": 1},
                    }
                },
            ]
        )
    )
    trend_by_day = {doc["_id"]: doc["count"] for doc in trend_docs}

    trend = []
    for i in range(TREND_DAYS):
        day = (since + timedelta(days=i)).strftime("%Y-%m-%d")
        trend.append({"date": day, "count": trend_by_day.get(day, 0)})

    total = sum(status_counts.values())

    return {
        "total": total,
        "pending": status_counts.get("pending", 0),
        "completed": status_counts.get("completed", 0),
        "processing": status_counts.get("processing", 0),
        "failed": status_counts.get("failed", 0),
        "audio_count": kind_counts.get("audio", 0),
        "text_count": kind_counts.get("text", 0),
        "trend": trend,
    }


@app.get("/api/dashboard/submissions")
async def dashboard_submissions(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    status: Optional[str] = Query(default=None),
    kind: Optional[str] = Query(default=None),
    date_from: Optional[str] = Query(default=None, description="YYYY-MM-DD, inclusive"),
    date_to: Optional[str] = Query(default=None, description="YYYY-MM-DD, inclusive"),
):
    query: dict = {"client_name": CLIENT_NAME}
    if status and status != "all":
        query["status"] = status
    if kind and kind != "all":
        query["kind"] = kind

    created_at_filter = {}
    if date_from:
        created_at_filter["$gte"] = parse_report_datetime(date_from)
    if date_to:
        created_at_filter["$lte"] = parse_report_datetime(date_to, end_of_day=True)
    if created_at_filter:
        query["created_at"] = created_at_filter

    total = submissions.count_documents(query)

    cursor = (
        submissions.find(query)
        .sort("created_at", -1)
        .skip((page - 1) * page_size)
        .limit(page_size)
    )

    items = [
        {
            "job_id": doc.get("job_id"),
            "kind": doc.get("kind"),
            "status": doc.get("status"),
            "batch_id": doc.get("batch_id"),
            "transcript_text": doc.get("transcript_text"),
            "summary": doc.get("summary"),
            "error": doc.get("error"),
            "audio_url": f"/api/audio/{doc.get('job_id')}" if doc.get("grid_id") else None,
            "latitude": doc.get("latitude"),
            "longitude": doc.get("longitude"),
            "accuracy": doc.get("accuracy"),
            "place_name": doc.get("place_name"),
            "created_at": (
                doc.get("created_at").astimezone(IST).isoformat()
                if doc.get("created_at")
                else None
                ),
        }
        for doc in cursor
    ]

    return {"items": items, "total": total, "page": page, "page_size": page_size}


@app.get("/api/dashboard/batches")
async def dashboard_batches(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    total = batches.count_documents({})
    cursor = (
        batches.find({})
        .sort("started_at", -1)
        .skip((page - 1) * page_size)
        .limit(page_size)
    )

    items = [
        {
            "batch_id": doc.get("batch_id"),
            "status": doc.get("status"),
            "total": doc.get("total"),
            "completed_count": doc.get("completed_count"),
            "failed_count": doc.get("failed_count"),
            "started_at": (
                doc.get("started_at").astimezone(IST).isoformat()
                if doc.get("started_at")
                else None
            ),
            "completed_at": (
                doc.get("completed_at").astimezone(IST).isoformat()
                if doc.get("completed_at")
                else None
            ),
        }
        for doc in cursor
    ]

    return {"items": items, "total": total, "page": page, "page_size": page_size}


# ---------------------------------------------------------------------------
# PDF report generation — see report.py; main.py just calls it.
# ---------------------------------------------------------------------------


@app.get("/api/dashboard/report")
async def dashboard_report(
    date_from: Optional[str] = Query(default=None, description="YYYY-MM-DD, inclusive"),
    date_to: Optional[str] = Query(default=None, description="YYYY-MM-DD, inclusive"),
):
    pdf_bytes = build_report_pdf(submissions, CLIENT_NAME, date_from, date_to)
    bits = [b for b in (date_from, date_to) if b]
    filename = "kural-feedback-report" + (f"_{'_to_'.join(bits)}" if bits else "") + ".pdf"
    return StreamingResponse(
        BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/health")
async def health():
    try:
        mongo_client.admin.command("ping")
        mongo_status = "connected"
    except Exception as exc:  # noqa: BLE001
        mongo_status = f"unreachable ({exc})"

    return {
        "status": "ok",
        "service": "Kural 1-Way API",
        "gemini_api_key": "loaded" if GEMINI_API_KEY else "missing",
        "model": GEMINI_MODEL,
        "mongodb": mongo_status,
        "batch_running": is_batch_running(),
    }