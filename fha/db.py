"""SQLite helpers and schemas.

raw.db    - original text of emails/documents/party master. Staff-only (re-identification, audit).
masked.db - everything the shipment engine, RAG and AI agent use. Contains tokens, never names.
"""
import json
import sqlite3
from datetime import date, datetime

from .config import MASKED_DB, RAW_DB


def _adapt(v):
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return v


def connect(path):
    db = sqlite3.connect(path, check_same_thread=False, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    return db


def masked():
    return connect(MASKED_DB)


def raw():
    return connect(RAW_DB)


def insert(db, table, rows):
    rows = list(rows)
    if not rows:
        return 0
    cols = list(rows[0].keys())
    db.executemany(f"INSERT OR REPLACE INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                   [[_adapt(r.get(c)) for c in cols] for r in rows])
    return len(rows)


MASKED_SCHEMA = """
DROP TABLE IF EXISTS jobs; DROP TABLE IF EXISTS containers; DROP TABLE IF EXISTS charges;
DROP TABLE IF EXISTS customs; DROP TABLE IF EXISTS permits; DROP TABLE IF EXISTS parties;
DROP TABLE IF EXISTS tariff; DROP TABLE IF EXISTS ref_kv; DROP TABLE IF EXISTS hs_ref; DROP TABLE IF EXISTS terminals;
DROP TABLE IF EXISTS tracker; DROP TABLE IF EXISTS emails; DROP TABLE IF EXISTS documents;
DROP TABLE IF EXISTS doc_fields; DROP TABLE IF EXISTS links;
CREATE TABLE jobs(job_no TEXT PRIMARY KEY, direction TEXT, party_id TEXT, bl_no TEXT, vessel TEXT,
  eta_etd TEXT, status TEXT, carrier_code TEXT, goods TEXT, hs_code TEXT);
CREATE TABLE containers(job_no TEXT, cntr_no TEXT, cntr_raw TEXT, size TEXT, type TEXT, seal TEXT, disch TEXT,
  gate_out TEXT, gate_in TEXT, empty_rtn TEXT, check_ok INT, PRIMARY KEY(job_no, cntr_no));
CREATE TABLE charges(job_no TEXT, ln INT, code TEXT, description TEXT, currency TEXT, amount REAL, rate REAL,
  amount_myr REAL, days INT, invoice TEXT, posted TEXT, PRIMARY KEY(job_no, ln));
CREATE TABLE customs(job_no TEXT PRIMARY KEY, form_type TEXT, form_no TEXT, submit_dt TEXT, status TEXT,
  appr_dt TEXT, hs_code TEXT, cif_myr REAL, duty_myr REAL);
CREATE TABLE permits(job_no TEXT PRIMARY KEY, prm_type TEXT, prm_no TEXT, appl_dt TEXT, appr_dt TEXT, status TEXT);
CREATE TABLE parties(party_id TEXT PRIMARY KEY, token TEXT, ptype TEXT, country TEXT);
CREATE TABLE tariff(carrier_code TEXT, carrier TEXT, import_free INT, export_free INT, tier_days INT,
  rate20 REAL, rate40 REAL, valid_from TEXT);
CREATE TABLE ref_kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE hs_ref(hs_code TEXT PRIMARY KEY, description TEXT, direction TEXT, permit TEXT);
CREATE TABLE terminals(code TEXT PRIMARY KEY, terminal TEXT);
CREATE TABLE tracker(sheet TEXT, row INT, job_no TEXT, bl_no TEXT, containers TEXT, date TEXT, cutoff TEXT,
  status TEXT, remarks TEXT, pic TEXT, PRIMARY KEY(sheet, row));
CREATE TABLE emails(email_id TEXT PRIMARY KEY, sent_at TEXT, sender_cat TEXT, carrier_code TEXT, party_id TEXT,
  from_token TEXT, subject TEXT, body TEXT);
CREATE TABLE documents(doc_id TEXT PRIMARY KEY, file TEXT, page_from INT, page_to INT, doc_type TEXT, source TEXT,
  quality REAL, rotation INT, withheld INT, text TEXT, fields TEXT);
CREATE TABLE links(kind TEXT, source_id TEXT, job_no TEXT, via TEXT, PRIMARY KEY(kind, source_id, job_no));
CREATE INDEX ix_links_job ON links(job_no);
"""

RAW_SCHEMA = """
DROP TABLE IF EXISTS raw_emails; DROP TABLE IF EXISTS raw_documents; DROP TABLE IF EXISTS raw_tracker;
CREATE TABLE raw_emails(email_id TEXT PRIMARY KEY, from_name TEXT, from_addr TEXT, subject TEXT, body TEXT);
CREATE TABLE raw_documents(doc_id TEXT PRIMARY KEY, text TEXT);
CREATE TABLE raw_tracker(sheet TEXT, row INT, customer TEXT, remarks TEXT, pic TEXT, cust_contact TEXT,
  PRIMARY KEY(sheet,row));
"""
