# from pymongo import MongoClient
# from gridfs import GridFS
# from bson import ObjectId
# import certifi
# import os


# # ==============================
# # MongoDB configuration
# # ==============================

# MONGO_URI = "YOUR_NEW_MONGODB_CONNECTION_STRING"
# DATABASE = "kural_oneway"

# MONGO_URI ="mongodb+srv://rbrightsingh_db_user:ilDuIl0FR0075hcA@cluster0.jviyzvf.mongodb.net/?appName=Cluster0"
# #  os.getenv("MONGODB_URI", "mongodb://localhost:27017")
# DATABASE ="kural_oneway"
# FILE_ID = "6a84509b622ad259b0c44d91"


# # ==============================
# # Connect to MongoDB
# # ==============================

# client = MongoClient(
#     MONGO_URI,
#     tls=True,
#     tlsCAFile=certifi.where()
# )

# db = client[DATABASE]

# file_object_id = ObjectId(FILE_ID)


# try:
#     # ==========================================
#     # Find which GridFS bucket contains the file
#     # ==========================================

#     print("Searching for audio file...")
#     print("File ID:", FILE_ID)

#     found_bucket = None

#     for collection_name in db.list_collection_names():

#         # GridFS file collections end with ".files"
#         if not collection_name.endswith(".files"):
#             continue

#         print("Checking:", collection_name)

#         file_collection = db[collection_name]

#         file_doc = file_collection.find_one({
#             "_id": file_object_id
#         })

#         if file_doc:
#             found_bucket = collection_name[:-6]  # remove ".files"

#             print("\nFILE FOUND!")
#             print("GridFS bucket:", found_bucket)
#             print("Filename:", file_doc.get("filename"))
#             print("Content type:", file_doc.get("contentType"))
#             print("Size:", file_doc.get("length"), "bytes")

#             break


#     # ==========================================
#     # File not found
#     # ==========================================

#     if found_bucket is None:
#         print("\nERROR: Audio file was not found.")

#         print("\nAvailable collections:")
#         for collection_name in db.list_collection_names():
#             print(" -", collection_name)

#         raise Exception(
#             f"GridFS file {FILE_ID} does not exist in any *.files collection."
#         )


#     # ==========================================
#     # Download the file
#     # ==========================================

#     fs = GridFS(db, collection=found_bucket)

#     grid_file = fs.get(file_object_id)

#     # Your database says mime_type = audio/webm
#     output_file = "audio.webm"

#     with open(output_file, "wb") as f:
#         while True:
#             chunk = grid_file.read(1024 * 1024)

#             if not chunk:
#                 break

#             f.write(chunk)


#     # ==========================================
#     # Show download location
#     # ==========================================

#     absolute_path = os.path.abspath(output_file)

#     print("\n================================")
#     print("Downloaded successfully!")
#     print("================================")
#     print("File:", output_file)
#     print("Saved at:", absolute_path)
#     print("Size:", os.path.getsize(output_file), "bytes")


# finally:
#     client.close()
from pymongo import MongoClient
from bson import ObjectId
import gridfs
import certifi
import os

MONGO_URI = "mongodb+srv://rbrightsingh_db_user:ilDuIl0FR0075hcA@cluster0.jviyzvf.mongodb.net/?appName=Cluster0"
DATABASE = "kural_oneway"
FILE_ID = ObjectId("6a8533f0d553e48ec35c4fa4")

client = MongoClient(
    MONGO_URI,
    tls=True,
    tlsCAFile=certifi.where()
)

db = client[DATABASE]

# IMPORTANT FIX: Specify the custom bucket name "audio_files"
fs = gridfs.GridFSBucket(db, bucket_name="audio_files")

try:
    client.admin.command("ping")
    print("MongoDB connected.")

    output_file = "audio.webm"

    # Open a download stream from the custom GridFS bucket
    with open(output_file, "wb") as f:
        print(f"Attempting to download file ID: {FILE_ID} from 'audio_files' bucket...")
        fs.download_to_stream(FILE_ID, f)
        
    print("\n==============================")
    print("DOWNLOAD COMPLETE")
    print("==============================")
    print("File saved to:", os.path.abspath(output_file))

except gridfs.errors.NoFile:
    print(f"\nERROR: File with ID {FILE_ID} was not found in the 'audio_files' bucket.")
    
except Exception as e:
    print(f"\nAn error occurred: {e}")

finally:
    client.close()