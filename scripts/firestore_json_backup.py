"""Backup criptografado e somente leitura do Firestore do Vinas.

Lê todas as coleções (com subcoleções), monta um tar.gz em memória com um
JSON por coleção + manifesto com contagens e SHA-256, e grava SOMENTE o
arquivo criptografado (AES-256-GCM). Texto puro nunca toca o disco.

Chave: BACKUP_PASSPHRASE (>= 32 caracteres) se existir; senão, derivada
por HKDF da chave privada da service account já usada pelos workflows
(FIREBASE_SERVICE_ACCOUNT). Quem baixar o artifact público só tem o
texto cifrado. Atenção: se a chave da service account for rotacionada,
cópias antigas só abrem com a chave antiga guardada — por isso o passo
recomendado é criar um BACKUP_PASSPHRASE dedicado e guardá-lo no
gerenciador de senhas.

Cota: antes de ler documentos, conta cada coleção com agregação e aborta
se a estimativa passar do teto (padrão 12.000 leituras, ~24% da cota
diária do Spark). Log só traz nomes de coleção e contagens, nunca valores.

Uso:
  python scripts/firestore_json_backup.py backup --out backup.enc
  python scripts/firestore_json_backup.py verify --input backup.enc
verify é o teste de restauração seco: descriptografa, confere manifesto,
hashes e contagens, sem escrever nada em produção.
"""
import argparse
import base64
import datetime
import gzip
import hashlib
import io
import json
import math
import os
import sys
import tarfile

PROJECT_ID = "vinnas-del-mar-finance"
MAGIC = b"VIBK1\n"
DEFAULT_MAX_READS = 12000


def _to_jsonable(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes_b64__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if hasattr(value, "latitude") and hasattr(value, "longitude"):
        return {"__geopoint__": [value.latitude, value.longitude]}
    if hasattr(value, "path") and hasattr(value, "parent"):
        return {"__ref__": value.path}
    to_datetime = getattr(value, "ToDatetime", None)
    if callable(to_datetime):
        return to_datetime().isoformat()
    return str(value)


def _key_material():
    passphrase = os.environ.get("BACKUP_PASSPHRASE", "")
    if passphrase:
        if len(passphrase) < 32:
            raise RuntimeError("BACKUP_PASSPHRASE precisa de pelo menos 32 caracteres")
        return passphrase.encode("utf-8"), "passphrase"
    raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "")
    if not raw:
        raise RuntimeError("sem BACKUP_PASSPHRASE nem FIREBASE_SERVICE_ACCOUNT")
    info = json.loads(raw)
    private_key = info.get("private_key", "")
    if info.get("project_id") != PROJECT_ID or not private_key:
        raise RuntimeError("service account fora do projeto esperado")
    return private_key.encode("utf-8"), "service-account"


def _derive_key(material, salt):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=b"vinas-firestore-backup-v1",
    ).derive(material)


def encrypt_payload(payload, material):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = os.urandom(16)
    nonce = os.urandom(12)
    header = json.dumps(
        {"v": 1, "salt": base64.b64encode(salt).decode(), "nonce": base64.b64encode(nonce).decode()},
        separators=(",", ":"),
    ).encode()
    ciphertext = AESGCM(_derive_key(material, salt)).encrypt(nonce, payload, MAGIC + header)
    return MAGIC + header + b"\n" + ciphertext


def decrypt_payload(blob, material):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not blob.startswith(MAGIC):
        raise RuntimeError("arquivo não é um backup VIBK1")
    header_line, ciphertext = blob[len(MAGIC):].split(b"\n", 1)
    header = json.loads(header_line)
    salt = base64.b64decode(header["salt"])
    nonce = base64.b64decode(header["nonce"])
    return AESGCM(_derive_key(material, salt)).decrypt(
        nonce, ciphertext, MAGIC + header_line
    )


def _dump_document(doc_ref, budget):
    budget["used"] += 1
    if budget["used"] > budget["max"]:
        raise RuntimeError("teto de leituras atingido durante a leitura; backup abortado")
    snapshot = doc_ref.get()
    data = snapshot.to_dict() or {}
    subcollections = {}
    for sub in doc_ref.collections():
        subcollections[sub.id] = [
            _dump_document(child, budget) for child in sub.list_documents()
        ]
    return {"id": doc_ref.id, "data": _to_jsonable(data), "subcollections": subcollections}


def _count_documents(documents):
    total = 0
    for doc in documents:
        total += 1
        for subdocs in doc["subcollections"].values():
            total += _count_documents(subdocs)
    return total


def _estimate_reads(collections):
    """Contagem por agregação: ~1 leitura por coleção, sem ler documentos."""
    total = 0
    for collection in collections:
        result = collection.count().get()
        total += int(result[0][0].value)
    return total


def build_payload(db, max_reads=DEFAULT_MAX_READS):
    collections = list(db.collections())
    estimate = _estimate_reads(collections)
    print("Estimativa de leituras (documentos de topo): %d" % estimate)
    if estimate > max_reads:
        raise RuntimeError(
            "estimativa de %d leituras passa do teto de %d; nada foi lido"
            % (estimate, max_reads)
        )
    budget = {"used": 0, "max": max_reads}
    files = {}
    manifest_collections = {}
    total = 0
    for collection in collections:
        documents = [
            _dump_document(doc, budget) for doc in collection.list_documents()
        ]
        count = _count_documents(documents)
        total += count
        body = json.dumps(
            {"collection": collection.id, "documents": documents},
            ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")
        name = "%s.json" % collection.id
        files[name] = body
        manifest_collections[collection.id] = {
            "documents": count,
            "sha256": hashlib.sha256(body).hexdigest(),
        }
        print("  %s: %d documentos" % (collection.id, count))
    manifest = {
        "project": PROJECT_ID,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "total_documents": total,
        "estimated_reads": estimate,
        "collections": manifest_collections,
    }
    files["manifest.json"] = json.dumps(manifest, indent=2).encode("utf-8")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, body in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return gzip.compress(buffer.getvalue()), manifest


def verify_payload(payload):
    raw = gzip.decompress(payload)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r") as tar:
        members = {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
    if "manifest.json" not in members:
        raise RuntimeError("manifesto ausente")
    manifest = json.loads(members["manifest.json"])
    if manifest.get("project") != PROJECT_ID:
        raise RuntimeError("projeto do manifesto não confere")
    total = 0
    for name, meta in manifest["collections"].items():
        body = members.get("%s.json" % name)
        if body is None:
            raise RuntimeError("coleção ausente na cópia: %s" % name)
        if hashlib.sha256(body).hexdigest() != meta["sha256"]:
            raise RuntimeError("hash não confere: %s" % name)
        parsed = json.loads(body)
        count = _count_documents(parsed["documents"])
        if count != meta["documents"]:
            raise RuntimeError("contagem não confere: %s" % name)
        total += count
        print("  %s: %d documentos OK" % (name, count))
    if total != manifest["total_documents"]:
        raise RuntimeError("total do manifesto não confere")
    print("Cópia íntegra: %d documentos, criada em %s" % (total, manifest["created_at"]))
    return manifest


def _connect():
    from google.cloud import firestore
    from google.oauth2 import service_account

    info = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    if info.get("project_id") != PROJECT_ID:
        raise RuntimeError("refusing to run against another project")
    return firestore.Client(
        project=PROJECT_ID,
        credentials=service_account.Credentials.from_service_account_info(info),
    )


def main(argv=None, db=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    backup = sub.add_parser("backup")
    backup.add_argument("--out", default="backup.enc")
    backup.add_argument("--max-reads", type=int, default=DEFAULT_MAX_READS)
    verify = sub.add_parser("verify")
    verify.add_argument("--input", required=True)
    args = parser.parse_args(argv)
    try:
        material, source = _key_material()
        if args.command == "backup":
            payload, manifest = build_payload(db or _connect(), args.max_reads)
            blob = encrypt_payload(payload, material)
            with open(args.out, "wb") as fh:
                fh.write(blob)
            print(
                "Backup criptografado gravado: %d bytes, %d documentos, chave via %s"
                % (len(blob), manifest["total_documents"], source)
            )
        else:
            with open(args.input, "rb") as fh:
                payload = decrypt_payload(fh.read(), material)
            verify_payload(payload)
        return 0
    except Exception as exc:
        print("ABORTED: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
