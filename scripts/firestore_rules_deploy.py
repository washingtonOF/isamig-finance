"""Publish firestore.rules via the Firebase Rules REST API.

The firebase CLI cannot be used here: `firebase deploy --only
firestore:rules` queries serviceusage.googleapis.com, and the service
account used by CI does not have permission for that service, so the
deploy fails with HTTP 403 "Permission denied to get service
[firestore.googleapis.com]". This script talks to the Firebase Rules
API (firebaserules.googleapis.com) directly and never calls the
Service Usage API or any other Google API.

What it does:
  1. Reads firestore.rules from the repository root.
  2. Creates a ruleset: POST /v1/projects/{project}/rulesets
  3. Creates the release "cloud.firestore" pointing at that ruleset:
     POST /v1/projects/{project}/releases. If the release already
     exists (HTTP 409), updates it instead:
     PATCH /v1/projects/{project}/releases/cloud.firestore
     ?updateMask=rulesetName
  4. Reads the release back and verifies it points at the new ruleset.

  * Project is locked to vinnas-del-mar-finance (fail-closed): the
    script refuses to run against any other project.
  * The log prints only the ruleset/release names and the API error
    text on failure. It never prints credentials or rule contents.

Run from the repository root:
  python scripts/firestore_rules_deploy.py [--rules-file firestore.rules]
Requires: FIREBASE_SERVICE_ACCOUNT (service-account JSON) or
GOOGLE_APPLICATION_CREDENTIALS pointing at vinnas-del-mar-finance.
Requires: google-auth (comes with firebase-admin).
"""

import argparse
import json
import os
import sys

PROJECT_ID = "vinnas-del-mar-finance"
RELEASE_ID = "cloud.firestore"
API_BASE = "https://firebaserules.googleapis.com/v1"
SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]


def _fail(message):
    raise RuntimeError(message)


def _credentials():
    """Authenticate, refusing any project other than PROJECT_ID."""
    import google.auth
    from google.oauth2 import service_account

    service_account_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT")
    if service_account_json:
        info = json.loads(service_account_json)
        if info.get("project_id") != PROJECT_ID:
            _fail(
                "refusing to run against project %r (expected %r)"
                % (info.get("project_id"), PROJECT_ID)
            )
        return service_account.Credentials.from_service_account_info(
            info, scopes=SCOPES
        )

    credentials_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if credentials_path:
        try:
            with open(credentials_path, "r", encoding="utf-8") as fh:
                info = json.load(fh)
            if isinstance(info, dict) and info.get("project_id") not in (None, PROJECT_ID):
                _fail(
                    "refusing to run against project %r (expected %r)"
                    % (info.get("project_id"), PROJECT_ID)
                )
        except (OSError, ValueError):
            # Not a readable service-account JSON (e.g. another credential
            # type); google.auth.default() will sort out authentication
            # below, and every API call is still scoped to PROJECT_ID.
            pass

    credentials, project = google.auth.default(scopes=SCOPES)
    if project not in (None, PROJECT_ID):
        _fail(
            "refusing to run against project %r (expected %r)"
            % (project, PROJECT_ID)
        )
    return credentials


def _api_error(response):
    """Extract the exact error text from a failed API response."""
    try:
        payload = response.json()
        error = payload.get("error", {})
        return "%s: %s" % (
            error.get("status", "HTTP %d" % response.status_code),
            error.get("message", response.text),
        )
    except ValueError:
        return "HTTP %d: %s" % (response.status_code, response.text)


def _create_ruleset(session, rules_content):
    """Create a ruleset from the firestore.rules contents."""
    url = "%s/projects/%s/rulesets" % (API_BASE, PROJECT_ID)
    response = session.post(
        url,
        json={
            "source": {
                "files": [
                    {"name": "firestore.rules", "content": rules_content}
                ]
            }
        },
    )
    if response.status_code != 200:
        _fail("create ruleset failed -- %s" % _api_error(response))
    ruleset = response.json()
    ruleset_name = ruleset.get("name")
    if not ruleset_name:
        _fail("create ruleset returned no name: %s" % response.text)
    print("Ruleset created: %s" % ruleset_name)
    return ruleset_name


def _publish_release(session, ruleset_name):
    """Point the cloud.firestore release at the new ruleset."""
    parent = "projects/%s" % PROJECT_ID
    release_name = "%s/releases/%s" % (parent, RELEASE_ID)
    body = {"name": release_name, "rulesetName": ruleset_name}

    response = session.post("%s/%s/releases" % (API_BASE, parent), json=body)
    if response.status_code == 200:
        print("Release created: %s" % release_name)
        return
    if response.status_code != 409:
        _fail("create release failed -- %s" % _api_error(response))

    # Release already exists: update it to the new ruleset.
    response = session.patch(
        "%s/%s?updateMask=rulesetName" % (API_BASE, release_name),
        json={"rulesetName": ruleset_name},
    )
    if response.status_code != 200:
        _fail("update release failed -- %s" % _api_error(response))
    print("Release updated: %s" % release_name)


def _verify_release(session, ruleset_name):
    """Read the release back and confirm it points at the new ruleset."""
    url = "%s/projects/%s/releases/%s" % (API_BASE, PROJECT_ID, RELEASE_ID)
    response = session.get(url)
    if response.status_code != 200:
        _fail("verify release failed -- %s" % _api_error(response))
    current = response.json().get("rulesetName")
    if current != ruleset_name:
        _fail(
            "release points at %r, expected %r" % (current, ruleset_name)
        )
    print("Verified: release %s points at %s" % (RELEASE_ID, ruleset_name))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rules-file",
        default="firestore.rules",
        help="Path to the rules file (default: firestore.rules).",
    )
    args = parser.parse_args(argv)

    try:
        from google.auth.transport.requests import AuthorizedSession

        with open(args.rules_file, "r", encoding="utf-8") as fh:
            rules_content = fh.read()
        if not rules_content.strip():
            _fail("rules file %r is empty" % args.rules_file)

        session = AuthorizedSession(_credentials())
        ruleset_name = _create_ruleset(session, rules_content)
        _publish_release(session, ruleset_name)
        _verify_release(session, ruleset_name)

        print(
            "Firestore rules published for project %s." % PROJECT_ID
        )
        return 0
    except Exception as exc:  # fail-closed: any error aborts with non-zero exit
        print("ABORTED: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
