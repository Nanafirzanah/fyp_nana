# ClamAV for SafeFile: the official image plus the settings the backend relies on.
#
#   docker build -t safefile-clamav clamav
#   docker run -d --name safefile-clamav -p 127.0.0.1:3310:3310 safefile-clamav
#
# The first start downloads the virus database (a few minutes, about 170 MB); the
# scanner answers once the signatures are loaded and needs about 1 GB of memory.
FROM clamav/clamav:stable

# - Stream and file limits above the largest upload (50 MB), so a big file is
#   scanned instead of refused.
# - AlertEncrypted*: a password-protected archive or document cannot be opened by
#   ClamAV. With these on, clamd reports it as "Heuristics.Encrypted.*", which the
#   backend treats as "allowed, but could not be fully scanned".
# - LogClean: clamd writes a line for every scan, clean ones ("OK") as well as
#   detections ("FOUND"), so its own log can be shown as evidence. A line has the time
#   and the verdict but no file name: the backend sends only the content (INSTREAM).
RUN sed -i \
      -e 's/^#StreamMaxLength .*/StreamMaxLength 60M/' \
      -e 's/^#MaxFileSize .*/MaxFileSize 60M/' \
      -e 's/^#MaxScanSize .*/MaxScanSize 200M/' \
      -e 's/^#AlertEncrypted yes/AlertEncrypted yes/' \
      -e 's/^#AlertEncryptedArchive yes/AlertEncryptedArchive yes/' \
      -e 's/^#AlertEncryptedDoc yes/AlertEncryptedDoc yes/' \
      -e 's/^#LogClean yes/LogClean yes/' \
      /etc/clamav/clamd.conf \
 && grep -E '^(StreamMaxLength|MaxFileSize|MaxScanSize|AlertEncrypted|LogClean)' /etc/clamav/clamd.conf

# Malaysian time in the log, so its lines can be matched with the app's Scan Log.
RUN apk add --no-cache tzdata
ENV TZ=Asia/Kuala_Lumpur

# Demo signatures (NOT real malware): harmless text files containing a SafeFile marker
# are reported as SafeFile.<Type>.Demo, to show several threat types in a demonstration.
# Copied at every start, because /var/lib/clamav is usually a volume that hides files
# put there while building the image.
COPY safefile-demo.ndb /safefile/
ENTRYPOINT ["/bin/sh", "-c", "cp /safefile/safefile-demo.ndb /var/lib/clamav/ && exec /init"]
