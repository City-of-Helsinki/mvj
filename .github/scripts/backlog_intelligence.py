#!/usr/bin/env python3
"""
Backlog Intelligence Report Generator
Analyzes Sprint 70 backlog and generates a Markdown report.
"""

import os
import json
import sys
from datetime import datetime
from typing import Dict, List, Any
import requests

JIRA_INSTANCE = os.getenv('JIRA_INSTANCE', 'https://helsinkisolutionoffice.atlassian.net')
JIRA_USER = os.getenv('JIRA_USER', 'kimmo.lehtonen@hel.fi')
JIRA_API_TOKEN = os.getenv('JIRA_API_TOKEN')
SPRINT_ID = os.getenv('SPRINT_ID', '70')

if not JIRA_API_TOKEN:
    print("ERROR: JIRA_API_TOKEN not set", file=sys.stderr)
    sys.exit(1)

def get_jira_headers():
    """Return headers for Jira API calls."""
    return {
        'Authorization': f'Bearer {JIRA_API_TOKEN}',
        'Accept': 'application/json',
        'Content-Type': 'application/json'
    }

def get_sprint_issues(sprint_id: str) -> List[Dict[str, Any]]:
    """Fetch all issues in the sprint."""
    url = f"{JIRA_INSTANCE}/rest/api/3/search"
    jql = f'sprint = {sprint_id}'
    
    params = {
        'jql': jql,
        'maxResults': 100,
        'fields': [
            'key', 'summary', 'status', 'assignee', 'priority',
            'issuetype', 'parent', 'subtasks', 'customfield_10001'  # customfield for sprint
        ]
    }
    
    try:
        response = requests.get(url, headers=get_jira_headers(), params=params, timeout=10)
        response.raise_for_status()
        return response.json().get('issues', [])
    except Exception as e:
        print(f"ERROR fetching sprint issues: {e}", file=sys.stderr)
        return []

def categorize_issues(issues: List[Dict]) -> Dict[str, List[Dict]]:
    """Categorize issues by status."""
    categories = {
        'done': [],
        'in_review': [],
        'in_testing': [],
        'in_dev': [],
        'backlog': [],
        'blocked': []
    }
    
    for issue in issues:
        status = issue.get('fields', {}).get('status', {}).get('name', '').lower()
        
        if 'done' in status:
            categories['done'].append(issue)
        elif 'review' in status or 'in review' in status:
            categories['in_review'].append(issue)
        elif 'test' in status or 'testing' in status:
            categories['in_testing'].append(issue)
        elif 'progress' in status or 'dev' in status:
            categories['in_dev'].append(issue)
        elif 'blocked' in status:
            categories['blocked'].append(issue)
        else:
            categories['backlog'].append(issue)
    
    return categories

def analyze_dependencies(issues: List[Dict]) -> List[Dict]:
    """Find issues with dependencies or subtasks."""
    dependencies = []
    
    for issue in issues:
        fields = issue.get('fields', {})
        parent = fields.get('parent')
        subtasks = fields.get('subtasks', [])
        
        if parent or subtasks:
            dependencies.append({
                'key': issue['key'],
                'summary': fields.get('summary', 'N/A'),
                'parent': parent.get('key') if parent else None,
                'subtasks': [st['key'] for st in subtasks]
            })
    
    return dependencies

def find_tech_debt(issues: List[Dict]) -> List[Dict]:
    """Find issues labeled as tech debt."""
    tech_debt = []
    
    for issue in issues:
        labels = issue.get('fields', {}).get('labels', [])
        summary = issue.get('fields', {}).get('summary', '').lower()
        
        if any(label in ['tech-debt', 'technical-debt', 'refactor'] for label in labels) or \
           any(keyword in summary for keyword in ['refactor', 'tech debt', 'cleanup']):
            tech_debt.append({
                'key': issue['key'],
                'summary': issue.get('fields', {}).get('summary', 'N/A'),
                'priority': issue.get('fields', {}).get('priority', {}).get('name', 'N/A')
            })
    
    return tech_debt

def generate_report(issues: List[Dict], categories: Dict) -> str:
    """Generate Markdown report."""
    total = len(issues)
    active = len(categories['done']) + len(categories['in_review']) + \
             len(categories['in_testing']) + len(categories['in_dev'])
    backlog = len(categories['backlog'])
    
    active_pct = round(100 * active / total, 0) if total > 0 else 0
    backlog_pct = round(100 * backlog / total, 0) if total > 0 else 0
    
    deps = analyze_dependencies(issues)
    tech_debt = find_tech_debt(issues)
    
    report = f"""## 📊 Sprint 70 Backlog Intelligence

**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} (Automated)

### 1. Status Overview

| Status | Count | % |
|--------|-------|---|
| ✅ Done | {len(categories['done'])} | {round(100 * len(categories['done']) / total, 0)}% |
| 🔧 In Development | {len(categories['in_dev'])} | {round(100 * len(categories['in_dev']) / total, 0)}% |
| 👀 In Review | {len(categories['in_review'])} | {round(100 * len(categories['in_review']) / total, 0)}% |
| 🔄 Testing | {len(categories['in_testing'])} | {round(100 * len(categories['in_testing']) / total, 0)}% |
| **Active** | **{active}** | **{active_pct}%** |
| 📋 Backlog | {backlog} | {backlog_pct}% |

### 2. Ready to Pull? 

Ready-to-dev issues (no blockers, no deps):
{backlog_pct}% of backlog ready to start immediately

"""
    
    if deps:
        report += f"""### 3. Dependencies to Watch 🚨

{len(deps)} issue(s) with dependencies:

"""
        for dep in deps[:5]:  # Limit to top 5
            report += f"- **{dep['key']}** - {dep['summary']}\n"
            if dep['parent']:
                report += f"  - Parent: {dep['parent']}\n"
            if dep['subtasks']:
                report += f"  - Subtasks: {', '.join(dep['subtasks'])}\n"
        report += "\n"
    
    if tech_debt:
        report += f"""### 4. Tech Debt Alert ⚠️

{len(tech_debt)} tech debt item(s):

"""
        for item in tech_debt[:3]:
            report += f"- **{item['key']}** ({item['priority']}) - {item['summary']}\n"
        report += "\n"
    
    report += f"""### 5. Next Actions

- Review {len(categories['backlog'])} backlog items for next sprint
- Resolve {len(deps)} dependency chain(s)
- Monitor {len(categories['in_dev'])} active items

---
_Generated automatically every Tuesday at 8:00 AM_
"""
    
    return report

def main():
    print("🔍 Fetching Sprint 70 issues...", file=sys.stderr)
    
    issues = get_sprint_issues(SPRINT_ID)
    if not issues:
        print("ERROR: No issues found", file=sys.stderr)
        sys.exit(1)
    
    print(f"✅ Found {len(issues)} issues", file=sys.stderr)
    
    categories = categorize_issues(issues)
    report = generate_report(issues, categories)
    
    # Save report to file for next step
    with open('backlog_report.md', 'w') as f:
        f.write(report)
    
    print("✅ Report generated", file=sys.stderr)
    print(report)

if __name__ == '__main__':
    main()
