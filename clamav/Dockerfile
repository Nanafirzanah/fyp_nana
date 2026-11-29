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
RUN sed -i \
      -e 's/^#StreamMaxLength .*/StreamMaxLength 60M/' \
      -e 's/^#MaxFileSize .*/MaxFileSize 60M/' \
      -e 's/^#MaxScanSize .*/MaxScanSize 200M/' \
      -e 's/^#AlertEncrypted yes/AlertEncrypted yes/' \
      -e 's/^#AlertEncryptedArchive yes/AlertEncryptedArchive yes/' \
      -e 's/^#AlertEncryptedDoc yes/AlertEncryptedDoc yes/' \
      /etc/clamav/clamd.conf \
 && grep -E '^(StreamMaxLength|MaxFileSize|MaxScanSize|AlertEncrypted)' /etc/clamav/clamd.conf
