#!/usr/bin/env python3
"""Pull open positions in Winnipeg and Brandon from major employers' own career sites.

Writes jobs.json next to this script. Standard library only.
Run:  python3 fetch_jobs.py
"""
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131 Safari/537.36")
PAUSE = 0.6  # seconds between pages on the same site, to stay polite
OUT = Path(__file__).with_name("jobs.json")


def get(url, data=None, headers=None, timeout=40):
    h = {"User-Agent": UA, "Accept-Language": "en-CA,en;q=0.9"}
    h.update(headers or {})
    for attempt in range(3):
        req = urllib.request.Request(url, data=data, headers=h)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode(r.headers.get_content_charset() or "utf-8", "replace")
        if body.strip():
            return body
        time.sleep(15 * (attempt + 1))  # site said "come back later"; wait and retry
    raise RuntimeError("site returned an empty page (busy or throttling)")


def clean(s):
    s = re.sub(r"<[^>]+>", " ", html.unescape(s or ""))
    return re.sub(r"\s+", " ", s).strip()


CITIES = ("Winnipeg", "Brandon")


def is_wpg(loc):
    """True when a location is in one of the cities this portal covers."""
    l = (loc or "").lower()
    return any(c.lower() in l for c in CITIES)


def city_of(loc):
    l = (loc or "").lower()
    found = [c for c in CITIES if c.lower() in l]
    return found[0] if len(found) == 1 else ("Winnipeg & Brandon" if found else "Multiple locations")


# ---------------------------------------------------------------- adapters

def sap_rmk(company, base, category):
    """SAP SuccessFactors career sites (jobs.<company>/search/), Winnipeg and Brandon."""
    jobs = []
    for city in CITIES:
        jobs += _sap_rmk(company, base, category, city)
        time.sleep(PAUSE)
    return jobs


def _sap_rmk(company, base, category, location):
    jobs, start, total = [], 0, None
    row_re = re.compile(r'<tr class="data-row">(.*?)</tr>', re.S)
    while True:
        q = urllib.parse.urlencode({"q": "", "locationsearch": location, "startrow": start})
        page = get(f"{base}/search/?{q}")
        if total is None:
            m = re.search(r"of <b>([\d,]+)", page)
            total = int(m.group(1).replace(",", "")) if m else 0
        rows = row_re.findall(page)
        if not rows:
            break
        for r in rows:
            a = re.search(r'class="jobTitle-link"[^>]*href="([^"]+)"[^>]*>([^<]+)|href="([^"]+)"[^>]*class="jobTitle-link">([^<]+)', r)
            if not a:
                continue
            href = a.group(1) or a.group(3)
            title = a.group(2) or a.group(4)
            loc = re.search(r'class="jobLocation">(.*?)</span>', r, re.S)
            date = re.search(r'class="jobDate">(.*?)</span>', r, re.S)
            fac = re.search(r'class="jobFacility">(.*?)</span>', r, re.S)
            typ = re.search(r'class="jobShifttype">(.*?)</span>', r, re.S)
            locstr = clean(loc.group(1)) if loc else location
            if not is_wpg(locstr):
                first = re.sub(r" *[+]?\d+ more.*$", "", locstr)
                locstr = location + " + other cities (" + first + ", …)"
            jobs.append({
                "company": company, "category": category,
                "title": clean(title),
                "location": locstr,
                "department": clean(fac.group(1)) if fac else "",
                "type": clean(typ.group(1)) if typ else "",
                "posted": parse_date(clean(date.group(1))) if date else "",
                "url": urllib.parse.urljoin(base, href),
            })
        start += len(rows)
        if start >= total:
            break
        time.sleep(PAUSE)
    return jobs


def phenom(company, base, category):
    jobs = []
    for city in CITIES:
        jobs += _phenom(company, base, category, city)
    return jobs


def _phenom(company, base, category, keyword):
    """Phenom career sites: results are embedded in the page as JSON."""
    jobs, frm, total = [], 0, None
    while True:
        q = urllib.parse.urlencode({"keywords": keyword, "from": frm})
        page = get(f"{base}/search-results?{q}")
        key = '"eagerLoadRefineSearch":'
        i = page.find(key)
        if i < 0:
            break
        data, _ = json.JSONDecoder().raw_decode(page[i + len(key):])
        total = data.get("totalHits", 0) if total is None else total
        batch = data.get("data", {}).get("jobs", [])
        if not batch:
            break
        for j in batch:
            locs = j.get("multi_location") or [j.get("location", "")]
            loc = next((l for l in locs if is_wpg(l)), j.get("location", ""))
            if not is_wpg(loc) and not is_wpg(j.get("title")):
                continue
            jobs.append({
                "company": company, "category": category,
                "title": clean(j.get("title")), "location": loc,
                "department": j.get("category", "") or "",
                "type": j.get("type", "") or j.get("jobType", "") or "",
                "posted": (j.get("postedDate") or "")[:10],
                "url": j.get("applyUrl") or f"{base}/job/{j.get('jobId')}",
            })
        frm += len(batch)
        if frm >= total:
            break
        time.sleep(PAUSE)
    # job page link is nicer than the direct apply link
    for j in jobs:
        if "/apply" in j["url"]:
            j["url"] = re.sub(r"/apply.*$", "", j["url"])
    return jobs


def oracle_hcm(company, host, site, category):
    jobs = []
    for city in CITIES:
        jobs += _oracle_hcm(company, host, site, category, city)
    return jobs


def _oracle_hcm(company, host, site, category, keyword):
    """Oracle Recruiting Cloud (CandidateExperience) public REST API."""
    jobs, off = [], 0
    while True:
        finder = f"findReqs;siteNumber={site},keyword={keyword},limit=50,offset={off},sortBy=POSTING_DATES_DESC"
        url = (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?"
               f"onlyData=true&expand=requisitionList.secondaryLocations&finder={urllib.parse.quote(finder, safe='=;,')}")
        d = json.loads(get(url, headers={"Accept": "application/json"}))["items"][0]
        reqs = d.get("requisitionList", [])
        for r in reqs:
            loc = r.get("PrimaryLocation", "")
            if not is_wpg(loc) and not any(is_wpg(s.get("Name")) for s in r.get("secondaryLocations") or []):
                continue
            jobs.append({
                "company": company, "category": category,
                "title": clean(r.get("Title")), "location": loc,
                "department": r.get("Organization") or r.get("JobFamily") or "",
                "type": r.get("WorkplaceType") or r.get("JobSchedule") or "",
                "posted": r.get("PostedDate", ""),
                "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r.get('Id')}",
            })
        off += len(reqs)
        if not reqs or off >= d.get("TotalJobsCount", 0):
            break
        time.sleep(PAUSE)
    return jobs


def workable(company, account, category):
    jobs, token = [], None
    while True:
        body = {"query": "", "location": [], "department": [], "worktype": [], "remote": []}
        if token:
            body["token"] = token
        d = json.loads(get(f"https://apply.workable.com/api/v3/accounts/{account}/jobs",
                           data=json.dumps(body).encode(),
                           headers={"Content-Type": "application/json", "Accept": "application/json"}))
        for j in d.get("results", []):
            loc = j.get("location") or {}
            locstr = ", ".join(x for x in (loc.get("city"), loc.get("region")) if x)
            if not is_wpg(locstr):
                continue
            jobs.append({
                "company": company, "category": category,
                "title": clean(j.get("title")), "location": locstr,
                "department": ", ".join(j.get("department") or []) if isinstance(j.get("department"), list) else (j.get("department") or ""),
                "type": j.get("type", "") or "",
                "posted": (j.get("published") or "")[:10],
                "url": f"https://apply.workable.com/{account}/j/{j.get('shortcode')}/",
            })
        token = d.get("nextPage")
        if not token:
            break
        time.sleep(PAUSE)
    return jobs


def careers_page(company, sub, category):
    """careers-page.com boards (server-rendered, 30 jobs a page)."""
    jobs, seen = [], set()
    for page in range(1, 30):
        s = get(f"https://{sub}.careers-page.com/?page={page}")
        cards = re.findall(r'<a href="(/jobs/[0-9a-f-]+)"\s+class="job-title-link"(.*?)>\s*<h2[^>]*>(.*?)</h2>', s, re.S)
        new = [c for c in cards if c[0] not in seen]
        if not new:
            break
        for href, attrs, title in new:
            seen.add(href)
            city = re.search(r'data-job-city="([^"]*)"', attrs)
            city = clean(city.group(1)) if city else ""
            if not is_wpg(city):
                continue
            jobs.append({"company": company, "category": category, "title": clean(title),
                         "location": city + ", MB", "department": "", "type": "", "posted": "",
                         "url": f"https://{sub}.careers-page.com{href}"})
        time.sleep(PAUSE)
    return jobs


def radancy(company, base, path, category):
    """Radancy / TalentBrew career sites: walk the Canada results, keep Winnipeg and Brandon."""
    jobs, seen = [], set()
    for page in range(1, 40):
        s = get(f"{base}{path}{'&' if '?' in path else '?'}p={page}")
        items = re.findall(r'<a[^>]+href="(/(?:en/)?job/[^"]+)"[^>]*>(.*?)</a>(.*?)</li>', s, re.S)
        new = [i for i in items if i[0] not in seen]
        if not new:
            break
        for href, inner, rest in new:
            seen.add(href)
            t = re.search(r'job-title">(.*?)<|<h2[^>]*>(.*?)</h2>', inner, re.S)
            title = clean((t.group(1) or t.group(2)) if t else inner)
            loc = re.search(r'(?:job-location|location)"?[^>]*>(.*?)<', inner + rest, re.S)
            loc = clean(loc.group(1)) if loc else ""
            if not is_wpg(loc):
                continue
            date = re.search(r'(?:date|job-date-posted)"?[^>]*>(.*?)<', inner + rest, re.S)
            jobs.append({"company": company, "category": category, "title": title, "location": loc,
                         "department": "", "type": "",
                         "posted": parse_date(clean(date.group(1))) if date else "",
                         "url": urllib.parse.urljoin(base, href)})
        time.sleep(PAUSE)
    return jobs


def smartrecruiters(company, cid, category):
    jobs = []
    for city in CITIES:
        off = 0
        while True:
            d = json.loads(get(f"https://api.smartrecruiters.com/v1/companies/{cid}/postings?"
                               + urllib.parse.urlencode({"city": city, "limit": 100, "offset": off})))
            for j in d.get("content", []):
                loc = j.get("location") or {}
                locstr = ", ".join(x for x in (loc.get("city"), loc.get("region")) if x)
                if not is_wpg(locstr):
                    continue
                jobs.append({"company": company, "category": category, "title": clean(j.get("name")),
                             "location": locstr, "department": (j.get("department") or {}).get("label", ""),
                             "type": (j.get("typeOfEmployment") or {}).get("label", ""),
                             "posted": (j.get("releasedDate") or "")[:10],
                             "url": f"https://jobs.smartrecruiters.com/{cid}/{j.get('id')}"})
            off += 100
            if off >= d.get("totalFound", 0):
                break
            time.sleep(PAUSE)
    return jobs


def ultipro(company, tenant, board, category):
    """UKG / UltiPro job board (recruiting.ultipro.ca)."""
    base = f"https://recruiting.ultipro.ca/{tenant}/JobBoard/{board}"
    jobs, skip = [], 0
    while True:
        body = json.dumps({"opportunitySearch": {"Top": 100, "Skip": skip, "QueryString": "", "Filters": [],
                           "OrderBy": [{"Value": "postedDateDesc", "PropertyName": "PostedDate", "Ascending": False}]},
                           "matchCriteria": {"PreferredJobs": [], "Educations": [], "LicenseAndCertifications": [],
                                             "Skills": [], "hasNoLicenses": False, "SkippedSkills": []}}).encode()
        d = json.loads(get(base + "/JobBoardView/LoadSearchResults", data=body, headers={"Content-Type": "application/json"}))
        for o in d.get("opportunities", []):
            cities = [((l.get("Address") or {}).get("City") or "") for l in o.get("Locations") or []]
            city = next((c for c in cities if is_wpg(c)), "")
            if city:
                jobs.append({"company": company, "category": category, "title": clean(o.get("Title")),
                             "location": f"{city}, MB", "department": "", "type": "",
                             "posted": (o.get("PostedDate") or "")[:10],
                             "url": f"{base}/OpportunityDetail?opportunityId={o['Id']}"})
        skip += 100
        if skip >= (d.get("totalCount") or 0):
            return jobs


def adp(company, cid, ccid, category):
    """ADP Workforce Now public career centre."""
    url = ("https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/job-requisitions?"
           + urllib.parse.urlencode({"cid": cid, "ccId": ccid, "lang": "en_CA", "locale": "en_CA", "$top": 200}))
    jobs = []
    for r in json.loads(get(url, headers={"Accept": "application/json"})).get("jobRequisitions", []):
        locs = [clean((l.get("nameCode") or {}).get("shortName")) for l in r.get("requisitionLocations", [])]
        loc = next((l for l in locs if is_wpg(l)), "")
        if not loc:
            continue
        jobs.append({"company": company, "category": category, "title": clean(r.get("requisitionTitle")),
                     "location": loc, "department": "", "type": "", "posted": (r.get("postDate") or "")[:10],
                     "url": "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?"
                            + urllib.parse.urlencode({"cid": cid, "ccId": ccid, "jobId": r.get("itemID"), "lang": "en_CA"})})
    return jobs


def brandon_u(company, category):
    s = get("https://www.brandonu.ca/jobs/")
    jobs, seen = [], set()
    for href, title in re.findall(r'<a[^>]+href="(https://www.brandonu.ca/jobs/job/[^"]+)"[^>]*>(.*?)</a>', s, re.S):
        t = clean(title)
        if href in seen or not t or t in seen:
            continue
        seen.update((href, t))
        jobs.append({"company": company, "category": category, "title": t,
                     "location": "Winnipeg, MB" if "winnipeg" in t.lower() else "Brandon, MB",
                     "department": "", "type": "", "posted": "", "url": href})
    return jobs


# ---------------------------------------------------------------- browser sites
# Some sites only show jobs in a real browser. browse_jobs.mjs (Node + your Chrome)
# opens them and writes browser_raw.json; these functions read that file.

RAW = Path(__file__).with_name("browser_raw.json")
_raw = None


def raw(name):
    global _raw
    if _raw is None:
        _raw = json.loads(RAW.read_text()) if RAW.exists() else {}
    r = _raw.get(name)
    if not r or r.get("error"):
        raise RuntimeError((r or {}).get("error") or "browser step did not run")
    return r


def mdy(s, fmt):
    try:
        return datetime.strptime(s.strip(), fmt).strftime("%Y-%m-%d")
    except ValueError:
        return ""


def b_hydro(company, category):
    r, jobs = raw("hydro"), []
    for line in r["text"].splitlines():
        c = [x.strip(" \xa0") for x in line.split("\t") if x.strip(" \xa0")]
        if len(c) != 6 or not re.match(r"\d{4}/\d\d/\d\d", c[3]):
            continue
        title, area, ref, posted, city, closing = c
        if not is_wpg(city) and "various" not in city.lower():
            continue
        jobs.append({"company": company, "category": category, "title": title.title(), "location": city,
                     "department": area, "type": "", "posted": posted.replace("/", "-"),
                     "closing": closing.replace("/", "-"), "ref": ref,
                     "url": "https://www.hydro.mb.ca/careers/search/#" + ref})
    return jobs


def b_city_wpg(company, category):
    r = raw("citywpg")
    jobs = []
    for m in re.finditer(r"\n([^\n]+)\nJob ID(\d+)\nLocation([^\n]*)\nDepartment([^\n]*)\nPosted Date([^\n]*)", r["text"]):
        title, jid, loc, dept, posted = (x.strip() for x in m.groups())
        jobs.append({"company": company, "category": category, "title": title, "location": "Winnipeg, MB",
                     "department": f"{loc} · {dept}".strip(" ·"), "type": "", "posted": mdy(posted, "%m/%d/%Y"),
                     "ref": jid, "url": "https://www.winnipeg.ca/careers#" + jid})
    return jobs


def b_um(company, category):
    jobs, seen = [], set()
    for c in raw("um")["rows"]:
        if len(c) < 4 or "Requisition No" not in c[0]:
            continue
        title, req = c[0].split("\n")[0].strip(), re.search(r"Requisition No: *(\d+)", c[0])
        req = req.group(1) if req else title
        if req in seen:
            continue
        seen.add(req)
        cat = re.search(r"Category: *(.*)", c[0])
        jobs.append({"company": company, "category": category, "title": title,
                     "location": "Winnipeg, MB (" + c[2].split("\n")[-1].strip() + ")",
                     "department": cat.group(1).strip().title() if cat else "", "type": c[1],
                     "posted": mdy(c[3].replace("/", " "), "%b %d %Y"), "ref": req,
                     "url": "https://viprecprod.ad.umanitoba.ca/default#" + req})
    return jobs


def b_cn(company, category):
    jobs, seen = [], set()
    for key in ("cn_wpg", "cn_bdn"):
        r = raw(key)
        for title, url in r["links"]:
            if "/job/" not in url or url in seen:
                continue
            m = re.search(re.escape(title) + r"\n([^\n]+)\nReq Id(\d+).*?Posting Start Date([^\n]+).*?Job Location([^\n]+)", r["text"], re.S)
            loc = (m.group(1).strip() if is_wpg(m.group(1)) else m.group(4).strip()) if m else ""
            if not is_wpg(loc):
                continue
            seen.add(url)
            jobs.append({"company": company, "category": category, "title": title, "location": loc,
                         "department": "", "type": "", "posted": mdy(m.group(3), "%m/%d/%y"), "url": url})
    return jobs


def b_assiniboine(company, category):
    r = raw("assiniboine")
    links = {t: u for t, u in r["links"]}
    jobs = []
    for c in r["rows"]:
        if len(c) != 3 or not is_wpg(c[2]) or c[0] == "Job Title":
            continue
        jobs.append({"company": company, "category": category, "title": c[0], "location": c[2],
                     "department": "", "type": c[1], "posted": "", "url": links.get(c[0], r["url"])})
    return jobs


def b_bsd(company, category):
    r, jobs = raw("bsd"), []
    for c in r["rows"]:
        if len(c) < 8 or not re.match(r"\d\d \w{3} \d{4}", c[6]):
            continue
        jobs.append({"company": company, "category": category, "title": c[3], "location": "Brandon, MB",
                     "department": c[4] or c[1], "type": c[2], "posted": mdy(c[6], "%d %b %Y"),
                     "closing": mdy(c[7][:11], "%d %b %Y"), "ref": c[0],
                     "url": "https://mb34.atrieveerp.com/postings-brandon/#" + c[0].split("(")[0]})
    return jobs


def b_dayforce(key, company, category):
    r = raw(key)
    base = re.sub(r"[?#].*$", "", r["url"]).rstrip("/")
    jobs, seen = [], set()
    for p in r.get("dayforce", []):
        if p["jobPostingId"] in seen:
            continue
        seen.add(p["jobPostingId"])
        locs = [l.get("formattedAddress", "") for l in p.get("postingLocations") or []]
        loc = next((l for l in locs if is_wpg(l)), "")
        if not loc:
            continue
        loc = re.sub(r",? *R\d\w \d\w\d|, Canada", "", loc)
        jobs.append({"company": company, "category": category, "title": clean(p.get("jobTitle")),
                     "location": loc, "department": "", "type": "",
                     "posted": (p.get("postingStartTimestampUTC") or "")[:10],
                     "closing": (p.get("postingExpiryTimestampUTC") or "")[:10],
                     "url": f"{base}/jobs/{p['jobPostingId']}"})
    return jobs


def manitoba_gov(company, category):
    """Province of Manitoba job opportunities RSS (all current postings)."""
    xml = get("http://jobsearch.gov.mb.ca/rss/newJobPostingsFeed.rss")
    root = ET.fromstring(xml.encode("utf-8", "replace").replace(b'encoding="ISO-8859-1"', b''))
    jobs = []
    for it in root.iter("item"):
        desc = html.unescape(it.findtext("description") or "")
        f = dict((clean(k), clean(v)) for k, v in re.findall(r"<strong>(.*?)</strong>:\s*(.*?)<br", desc))
        loc = f.get("Location(s)", "")
        if not is_wpg(loc):
            continue
        jobs.append({
            "company": company, "category": category,
            "title": clean(it.findtext("title")), "location": loc,
            "department": f.get("Department", ""),
            "type": f.get("Job Type(s)", ""),
            "posted": f.get("Posted Date", ""),
            "closing": f.get("Closing Date", ""),
            "salary": f.get("Salary(s)", ""),
            "url": (it.findtext("link") or "").strip(),
        })
    return jobs


def parse_date(s):
    for fmt in ("%b %d, %Y", "%d %b %Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s.strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return s


# ---------------------------------------------------------------- sources

JOBBANK_CAT = "Other employers"

# Job Bank doesn't give an industry, so guess it from the job title and employer name.
# First match wins; the order puts specific trades ahead of broad words.
INDUSTRY_WORDS = [
    ("Tech", r"software|developer|programmer|web\b|data\b|network|it support|help desk|information technology|\(it\)|computer|cyber|tech\b|digital"),
    ("Transportation", r"truck|driver|transport|freight|logistic|courier|dispatch|cargo|shipping|warehous|forklift|bus\b|delivery|carrier|express|haul|moving|aviation|airline"),
    ("Health care", r"nurs|dieti|dietary|health|clinic|dental|denti|pharmac|therap|physio|medical|home care|care aide|caregiver|personal support|seniors|chiropract|optom|massage|counsell|psycholog|veterinar|animal"),
    ("Hospitality", r"cook|chef|restaurant|kitchen|food service|food counter|server|baker|bakery|hotel|\binn\b|motel|\bbar\b|grill|pizza|caf[eé]|catering|dishwasher|bartender|lounge|pub\b|sushi|shawarma|wok|tandoor|curry|diner|bistro|chutney|hut\b"),
    ("Trades & construction", r"construct|carpent|electric|plumb|roof|renovat|weld|mechanic|technician|contractor|painter|hvac|millwright|mason|drywall|concrete|landscap|machinist|heavy equipment|operator|labourer|installer|repair|auto|lube|glass|flooring|framing"),
    ("Education", r"teacher|nanny|early childhood|educator|tutor|daycare|child care|childcare|school|instructor|learning"),
    ("Insurance & finance", r"account|bookkeep|financ|bank|insurance|payroll|audit|tax\b|mortgage|invest|credit"),
    ("Agriculture & food", r"farm|agricultur|food process|meat|butcher|grain|greenhouse|dairy|poultry|crop|livestock"),
    ("Aerospace & manufacturing", r"manufactur|machine operator|assembl|production|fabricat|plant\b|industr|packag|metal|plastic"),
    ("Retail & services", r"retail|sales|groom|cashier|store|shop|nail|salon|spa\b|barber|hair|esthetic|clean|janitor|dry clean|security|customer service|real estate|realty|property|household|laundry"),
    ("Office & professional", r"manager|administrat|assistant|clerk|reception|human resources|marketing|law\b|legal|lawyer|consult|engineer|architect|supervisor|coordinator|office|purchas"),
]


def guess_industry(title, company):
    for text in (title.lower(), company.lower()):  # the job title decides; the employer name is a fallback
        for name, words in INDUSTRY_WORDS:
            if re.search(words, text):
                return name
    return JOBBANK_CAT


def jobbank():
    """Canada's Job Bank: every Manitoba posting, kept when it is in Winnipeg or Brandon.
    Its robots.txt asks for 5 seconds between requests, so ~90 pages take ~8 minutes."""
    base = "https://www.jobbank.gc.ca/jobsearch/jobsearch?fprov=MB&sort=D&page="
    jobs, seen = [], set()
    for page in range(1, 200):
        for attempt in range(3):  # the site is sometimes slow; wait and try again
            try:
                body = get(base + str(page), timeout=90)
                break
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(20)
        arts = re.findall(r'<article id="article-(\d+)"(.*?)</article>', body, re.S)
        new = [a for a in arts if a[0] not in seen]
        if not new:
            break
        for jid, a in new:
            seen.add(jid)
            f = lambda cls, tag="li": clean(re.sub(r'<span class="wb-inv">.*?</span>', ' ', (re.search(rf'<{tag} class="{cls}">(.*?)</{tag}>', a, re.S) or [None, ''])[1]))
            loc = f("location")
            if not is_wpg(loc):
                continue
            try:
                posted = datetime.strptime(f("date"), "%B %d, %Y").strftime("%Y-%m-%d")
            except ValueError:
                posted = ""
            tw = re.search(r'<span class="telework">(.*?)</span>', a, re.S)
            jobs.append({"title": f("noctitle", "span")[:1].upper() + f("noctitle", "span")[1:], "company": f("business") or "Employer on Job Bank",
                         "workplace": clean(tw.group(1)) if tw else "", "_jbid": jid,
                         "location": loc, "posted": posted, "salary": f("salary").replace("Salary ", ""),
                         "category": guess_industry(f("noctitle", "span"), f("business")), "url": f"https://www.jobbank.gc.ca/jobsearch/jobposting/{jid}"})
        time.sleep(5)
    # Job Bank's card doesn't say full or part time, but its search can filter by it:
    # one short extra pass collects the part-time postings, the rest are full time.
    part = set()
    try:
        for page in range(1, 40):
            time.sleep(5)
            body = get("https://www.jobbank.gc.ca/jobsearch/jobsearch?fprov=MB&fper=L&fper=P&sort=D&page=" + str(page), timeout=90)
            ids = set(re.findall(r'<article id="article-(\d+)"', body)) - part
            if not ids:
                break
            part |= ids
        for j in jobs:
            j["schedule"] = "Part time" if j["_jbid"] in part else "Full time"
    except Exception as e:
        print(f"  Job Bank part-time pass failed: {e}", file=sys.stderr)
    for j in jobs:
        j.pop("_jbid", None)
    return jobs


def schedule_of(j):
    """Full time / Part time / Casual from what the employer's posting says, else ''."""
    if j.get("schedule"):
        return j["schedule"]
    t = " ".join([j.get("type") or "", j.get("title") or ""]).lower()
    if re.search(r"part[- ]?time|\bpt\b", t):
        return "Part time"
    if re.search(r"casual|on[- ]call|seasonal|relief", t):
        return "Casual"
    if re.search(r"full[- ]?time|\bfull\b|\bft\b|regular/full", t):
        return "Full time"
    return ""


def workplace_of(j):
    """Remote / Hybrid / On site when the posting says so, else ''."""
    t = " ".join([j.get("workplace") or "", j.get("type") or "", j.get("title") or "", j.get("location") or ""]).lower()
    if re.search(r"hybrid", t):
        return "Hybrid"
    if re.search(r"remote|work from home|telework|virtual", t):
        return "Remote"
    if re.search(r"on[- ]?site|in[- ]office", t):
        return "On site"
    return ""


SOURCES = [
    ("Canada Job Bank", jobbank),
    # Winnipeg
    ("Province of Manitoba", lambda: manitoba_gov("Province of Manitoba", "Government")),
    ("Shared Health / WRHA / Prairie Mountain Health", lambda: sap_rmk("Shared Health / WRHA / Prairie Mountain Health", "https://careers.wrha.mb.ca", "Health care")),
    ("Canada Life", lambda: sap_rmk("Canada Life", "https://jobs.canadalife.com", "Insurance & finance")),
    ("Wawanesa Insurance", lambda: sap_rmk("Wawanesa Insurance", "https://jobs.wawanesa.com", "Insurance & finance")),
    ("Bell MTS", lambda: phenom("Bell MTS", "https://jobs.bell.ca/ca/en", "Telecom & media")),
    ("Bison Transport", lambda: phenom("Bison Transport", "https://bisontransport.phenompro.com/ca/en", "Transportation")),
    ("StandardAero", lambda: oracle_hcm("StandardAero", "cva.fa.us1.oraclecloud.com", "CX_3", "Aerospace & manufacturing")),
    ("New Flyer", lambda: workable("New Flyer", "new-flyer", "Aerospace & manufacturing")),
    ("Nutrien", lambda: sap_rmk("Nutrien", "https://jobs.nutrien.com/North-America", "Agriculture & food")),
    ("Magellan Aerospace", lambda: sap_rmk("Magellan Aerospace", "https://careers.magellan.aero", "Aerospace & manufacturing")),
    ("Canad Inns", lambda: careers_page("Canad Inns", "canad-inns", "Hospitality")),
    ("Boeing Canada", lambda: radancy("Boeing Canada", "https://jobs.boeing.com", "/location/canada-jobs/185/6251999/2", "Aerospace & manufacturing")),
    ("Cargill", lambda: radancy("Cargill", "https://careers.cargill.com", "/en/location/canada-jobs/23251/6251999/2", "Agriculture & food")),
    ("Maple Leaf Foods", lambda: smartrecruiters("Maple Leaf Foods", "MapleLeafFoodsInc", "Agriculture & food")),
    ("Manitoba Hydro", lambda: b_hydro("Manitoba Hydro", "Utilities")),
    ("City of Winnipeg", lambda: b_city_wpg("City of Winnipeg", "Government")),
    ("University of Manitoba", lambda: b_um("University of Manitoba", "Education")),
    ("CN", lambda: b_cn("CN", "Transportation")),
    ("Price Industries", lambda: b_dayforce("df_price", "Price Industries", "Aerospace & manufacturing")),
    ("Manitoba Blue Cross", lambda: b_dayforce("df_bluecross", "Manitoba Blue Cross", "Insurance & finance")),
    # Brandon
    ("City of Brandon", lambda: b_dayforce("df_citybrandon", "City of Brandon", "Government")),
    ("Westman Communications", lambda: b_dayforce("df_westman", "Westman Communications", "Telecom & media")),
    ("Brandon University", lambda: brandon_u("Brandon University", "Education")),
    ("Assiniboine College", lambda: b_assiniboine("Assiniboine College", "Education")),
    ("Brandon School Division", lambda: b_bsd("Brandon School Division", "Education")),
    ("TransX", lambda: adp("TransX", "0fde836a-d336-4a11-856a-246a4dd1964b", "19000101_000001", "Transportation")),
    ("Cargojet", lambda: ultipro("Cargojet", "CAR5000CJT", "3bdb0a52-04dc-4fa4-91cd-d80afd88843d", "Transportation")),
    ("Calm Air", lambda: b_dayforce("df_calmair", "Calm Air", "Transportation")),
    ("Behlen Industries", lambda: adp("Behlen Industries", "56385b92-402c-477a-89b4-4599bbee0c03", "9200100492459_2", "Aerospace & manufacturing")),
]

# Employers whose career sites block automated reading (a "verify you are human"
# check, or a hard block), or forbid it in their terms. Shown as links.
MANUAL = [
    {"company": "Manitoba Public Insurance (MPI)", "reason": "Site returns an error to automated visits", "category": "Insurance & finance", "url": "https://careers-mpi.icims.com/jobs/search"},
    {"company": "Red River College Polytechnic", "reason": "\"Verify you are human\" check", "category": "Education", "url": "https://www.rrc.ca/careers/"},
    {"company": "University of Winnipeg", "reason": "Site blocks automated visits", "category": "Education", "url": "https://www.uwinnipeg.ca/human-resources/careers/"},
    {"company": "Manitoba Liquor & Lotteries", "reason": "Site terms forbid copying job listings", "category": "Government", "url": "https://gjobs.neogov.ca/careers/mbll/"},
    {"company": "IG Wealth Management", "reason": "Job site format not supported yet", "category": "Insurance & finance", "url": "https://career17.sapsf.com/career?company=investorsgP&site=VjItV2MrL0E5UUoyRmlYT2ZLVXV2OWV0UT09"},
    {"company": "Richardson International", "reason": "\"Verify you are human\" check", "category": "Agriculture & food", "url": "https://www.richardson.ca/careers"},
    {"company": "Palliser Furniture", "reason": "No openings listed when checked", "category": "Aerospace & manufacturing", "url": "https://www.palliser.com/careers"},
    {"company": "Pollard Banknote", "reason": "\"Verify you are human\" check", "category": "Aerospace & manufacturing", "url": "https://www.pollardbanknote.com/careers/"},
    {"company": "Winnipeg Airports Authority", "reason": "\"Verify you are human\" check", "category": "Transportation", "url": "https://www.ywg.ca/careers"},
    {"company": "Gardewine", "reason": "No job list on site; drivers apply by form", "category": "Transportation", "url": "https://gardewine.com/careers/"},
    {"company": "Arnold Bros. Transport", "reason": "No job list on site; drivers apply by form", "category": "Transportation", "url": "https://arnoldbros.com/careers/"},
    {"company": "Trimac Transportation", "reason": "Job site returns an error to automated visits", "category": "Transportation", "url": "https://careers-trimac.icims.com/"},
    {"company": "Purolator", "reason": "Job site did not respond to automated visits", "category": "Transportation", "url": "https://jobs.purolator.com/"},
    {"company": "Perimeter Aviation", "reason": "Site blocks automated visits", "category": "Transportation", "url": "https://www.perimeter.ca/careers"},
    {"company": "CPKC", "reason": "Bot-protection page blocks automated visits", "category": "Transportation", "url": "https://www.cpkcr.com/en/careers"},
    {"company": "SkipTheDishes", "reason": "\"Verify you are human\" check", "category": "Tech", "url": "https://www.skipthedishes.com/careers"},
    {"company": "Koch Fertilizer (Brandon)", "reason": "Job site blocks automated searches", "category": "Agriculture & food", "url": "https://www.kochcareers.com/"},
]


def run(item):
    name, fn = item
    t = time.time()
    try:
        jobs = fn()
        print(f"  {name:28s} {len(jobs):5d} jobs  ({time.time() - t:.0f}s)", file=sys.stderr)
        return name, jobs, None
    except Exception as e:  # keep going if one site is down
        print(f"  {name:28s} FAILED: {e}", file=sys.stderr)
        return name, [], str(e)


def main():
    print("Opening browser-only career sites (Chrome)...", file=sys.stderr)
    node = Path(__file__).with_name("browse_jobs.mjs")
    try:
        import subprocess
        subprocess.run(["node", str(node)], cwd=node.parent, timeout=900, check=False)
    except Exception as e:
        print(f"  browser step skipped: {e}", file=sys.stderr)
    print("Fetching Winnipeg and Brandon job postings...", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(run, SOURCES))
    previous = {}
    if OUT.exists():  # reuse last good results for a site that fails this time
        try:
            for j in json.loads(OUT.read_text()).get("jobs", []):
                previous.setdefault(j.get("source", j["company"]), []).append(j)
        except ValueError:
            pass
    jobs, status = [], []
    for name, js, err in results:
        if err and previous.get(name):
            js = previous[name]
            err = f"{err} — showing jobs from the last successful check"
        seen = set()
        for j in js:
            key = (j["url"], j["title"])
            if key in seen:
                continue
            seen.add(key)
            j["city"] = city_of(j["location"])
            j["source"] = name
            j["schedule"] = schedule_of(j)
            j["workplace"] = workplace_of(j)
            jobs.append(j)
        status.append({"company": name, "count": len(seen), "error": err})
    out = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "jobs": jobs, "sources": status, "manual": MANUAL,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"Total: {len(jobs)} jobs -> {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
