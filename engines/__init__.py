"""Developer A's document processing stages."""

from threading import Lock

# Serialize PyMuPDF calls within each process, including local retries.
_PDF_LOCK = Lock()
