r"""
Demo helper: put an EICAR test file straight into S3 and the Documents table, so you can show
the "Virus found" warning when downloading or viewing an unlocked file.

The app refuses to upload an infected file, so the only way to have one stored is to bypass the
upload. EICAR is the standard harmless antivirus test string; it cannot harm anything.

Run from the backend folder (it uses backend/.env and your AWS credentials):

    venv\Scripts\python tools\plant_eicar.py                      # add eicar-demo.txt
    venv\Scripts\python tools\plant_eicar.py --remove              # delete it again
    venv\Scripts\python tools\plant_eicar.py --department finance --email someone@kiffah.test
    venv\Scripts\python tools\plant_eicar.py --sample ransomware   # also: trojan, spyware

The other samples are SafeFile's own demo markers, not malware: ClamAV only flags them
because of clamav/safefile-demo.ndb, so they show what different threat types look like.
"""

import argparse
import io
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import dynamodb_client  # noqa: E402
import s3_client  # noqa: E402

NAME = "eicar-demo.txt"
# Built in two pieces so this file is not flagged by an antivirus on your computer.
EICAR = (r"X5O!P%@AP[4\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*").encode()

# Harmless text that only SafeFile's demo signatures recognise (clamav/safefile-demo.ndb).
DEMO_MARKERS = {
    "ransomware": "SAFEFILE-DEMO-RANSOMWARE-7F3A9C",
    "trojan": "SAFEFILE-DEMO-TROJAN-7F3A9C",
    "spyware": "SAFEFILE-DEMO-SPYWARE-7F3A9C",
}


def sample(kind: str) -> tuple[str, bytes]:
    """File name and content of one demo sample."""
    if kind == "eicar":
        return NAME, EICAR
    text = f"SafeFile demo file. This is not malware.\n{DEMO_MARKERS[kind]}\n"
    return f"demo-{kind}.txt", text.encode()


def find(department: str, name: str) -> list[dict]:
    return [d for d in dynamodb_client.get_documents_by_department(department) if d["display_name"] == name]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--department", default="management")
    parser.add_argument("--email", default="admin@safefile.test", help="shown as the uploader")
    parser.add_argument("--remove", action="store_true", help="delete the demo file again")
    parser.add_argument("--sample", default="eicar", choices=["eicar", *DEMO_MARKERS])
    args = parser.parse_args()
    name, content = sample(args.sample)

    if args.remove:
        docs = find(args.department, name)
        for doc in docs:
            s3_client.delete_file_by_key(doc["s3_key"])
            dynamodb_client.delete_document(args.department, doc["file_id"])
        print(f"Removed {len(docs)} copy of {name} from {args.department}.")
        return

    if find(args.department, name):
        print(f"{name} is already in {args.department}. Use --remove first.")
        return
    file_id = str(uuid.uuid4())
    key = f"{args.department}/{file_id}"
    s3_client.upload_file_by_key(io.BytesIO(content), key, "text/plain")
    dynamodb_client.create_document(
        department=args.department,
        file_id=file_id,
        display_name=name,
        s3_key=key,
        uploaded_by=args.email,
        file_size=len(content),
        content_type="text/plain",
        folder_id=None,
    )
    print(f"Added {name} to {args.department}. Refresh My Files, then press Download or View on it.")
    print(rf"Remove it afterwards with:  venv\Scripts\python tools\plant_eicar.py --sample {args.sample} --remove")


if __name__ == "__main__":
    main()
