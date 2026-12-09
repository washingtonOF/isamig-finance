import firebase_admin
from firebase_admin import firestore
from document_hash import document_key
from registration_validation import resolve_registration
from registration_contacts import apply_contacts

def process(db):
    residents = {doc.id: doc.to_dict() for doc in db.collection("residents").stream()}
    for claim in db.collection("registration_claims").stream():
        data = claim.to_dict()
        if data.get("processedAt"):
            continue
        # Pass the whole claim: it may carry only a "cpfKey" if its
        # plaintext CPF was already scrubbed.
        result = resolve_registration(data, residents)
        batch = db.batch()
        batch.set(db.collection("registration_review_private").document(claim.id), {
            "result": result,
            "processedAt": firestore.SERVER_TIMESTAMP,
        })
        # Identical public-facing status for every result; no CPF lookup oracle.
        claim_update = {
            "processedAt": firestore.SERVER_TIMESTAMP,
            "status": "awaiting_review",
        }
        # Stop persisting the plaintext CPF in the claim: keep only its
        # HMAC key for the later approval/contact steps, and delete the
        # plaintext field. The claim still needs a CPF to be matched at all,
        # so when no usable document is present nothing is scrubbed.
        key = document_key(data.get("cpf")) if data.get("cpf") else data.get("cpfKey")
        if key and not data.get("cpfKey"):
            claim_update["cpfKey"] = key
        if data.get("cpf"):
            claim_update["cpf"] = firestore.DELETE_FIELD
        batch.update(claim.reference, claim_update)
        batch.commit()

def process_approved_contacts(db):
    for decision in db.collection("registration_decisions").where("decision", "==", "approved").stream():
        apply_contacts(db.transaction(), db, decision.id)

if __name__ == "__main__":
    firebase_admin.initialize_app()
    db = firestore.client()
    process(db)
    process_approved_contacts(db)
