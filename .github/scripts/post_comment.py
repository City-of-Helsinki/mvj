#!/usr/bin/env python3
"""
Post Backlog Intelligence Report as Jira Comment
Adds generated report to MVJ-1518 and mentions the assignee.
"""

import os
import sys
import requests
from pathlib import Path

JIRA_INSTANCE = os.getenv('JIRA_INSTANCE', 'https://helsinkisolutionoffice.atlassian.net')
JIRA_USER = os.getenv('JIRA_USER', 'kimmo.lehtonen@hel.fi')
JIRA_API_TOKEN = os.getenv('JIRA_API_TOKEN')
REPORT_FILE = os.getenv('REPORT_FILE', 'backlog_report.md')
ASSIGNEE_ID = os.getenv('ASSIGNEE_ID')  # 61960ffa657a050070371a62
ISSUE_KEY = 'MVJ-1518'

if not JIRA_API_TOKEN:
    print("ERROR: JIRA_API_TOKEN not set", file=sys.stderr)
    sys.exit(1)

def get_jira_headers():
    """Return headers for Jira API calls."""
    import base64
    # Use Basic Auth: base64(email:token)
    auth_str = base64.b64encode(f"{JIRA_USER}:{JIRA_API_TOKEN}".encode()).decode()
    return {
        'Authorization': f'Basic {auth_str}',
        'Accept': 'application/json',
        'Content-Type': 'application/json'
    }

def read_report(filename: str) -> str:
    """Read the generated report from file."""
    if not Path(filename).exists():
        print(f"ERROR: Report file not found: {filename}", file=sys.stderr)
        sys.exit(1)
    
    with open(filename, 'r') as f:
        return f.read()

def post_comment(issue_key: str, body: str, mention_account_id: str = None) -> bool:
    """Post comment to Jira issue."""
    url = f"{JIRA_INSTANCE}/rest/api/2/issue/{issue_key}/comments"
    
    # Build mention prefix if assignee ID provided
    mention_prefix = ""
    if mention_account_id:
        mention_prefix = f"[~{mention_account_id}] "
    
    payload = {
        "body": mention_prefix + body
    }
    
    try:
        response = requests.post(
            url,
            json=payload,
            headers=get_jira_headers(),
            timeout=10
        )
        
        if response.status_code in [200, 201]:
            comment_id = response.json().get('id', 'unknown')
            print(f"✅ Comment posted successfully (ID: {comment_id})", file=sys.stderr)
            return True
        else:
            print(f"ERROR: Failed to post comment (HTTP {response.status_code})", file=sys.stderr)
            print(f"Response: {response.text}", file=sys.stderr)
            return False
    except Exception as e:
        print(f"ERROR posting comment: {e}", file=sys.stderr)
        return False

def main():
    print(f"📝 Reading report from {REPORT_FILE}...", file=sys.stderr)
    report_body = read_report(REPORT_FILE)
    
    print(f"💬 Posting to {ISSUE_KEY}...", file=sys.stderr)
    success = post_comment(ISSUE_KEY, report_body, ASSIGNEE_ID)
    
    if not success:
        sys.exit(1)
    
    print(f"✅ Report posted to {ISSUE_KEY}", file=sys.stderr)

if __name__ == '__main__':
    main()
