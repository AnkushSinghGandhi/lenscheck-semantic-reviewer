"""Versioned JSON contracts Lenscheck produces for other tools. Data only: this package imports nothing from
Lenscheck. Read the files with importlib.resources.files("lenscheck.contracts")."""
EVIDENCE_SCHEMA = "lenscheck.review-evidence"
EVIDENCE_VERSION = "1.0"     # major.minor: a minor only adds optional fields; a consumer refuses an unknown major
