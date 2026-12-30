"""Read-only, owner-scoped Debian dependency preflight and journal metadata."""
import hashlib
import json
import re

PACKAGE = r"[a-z0-9][a-z0-9+.-]{0,79}(?::[a-z0-9][a-z0-9-]{0,31})?"
VERSION = r"[A-Za-z0-9][A-Za-z0-9.+:~_-]{0,127}"
PACKAGE_LIST = dict(type="array", items=dict(type="string",pattern="^"+PACKAGE+"$"),
                    minItems=1,maxItems=8,uniqueItems=True)
PAYLOAD = dict(type="object",properties={"packages":PACKAGE_LIST},required=["packages"],
               additionalProperties=False)


def package_status(packages, capture):
    readings={}
    for package in packages:
        code,raw=capture(("/usr/bin/dpkg-query","-W","-f=${binary:Package}\t${Version}\t${db:Status-Abbrev}\n",
                          "--",package))
        item={"status":code}
        if code=="OK":
            fields=raw.rstrip("\n").split("\t")
            if (len(fields)!=3 or not re.fullmatch(PACKAGE,fields[0])
                    or fields[0].split(":")[0]!=package.split(":")[0]
                    or (":" in package and fields[0]!=package)
                    or not re.fullmatch(VERSION,fields[1])
                    or not re.fullmatch(r"[a-zA-Z? ]{3}",fields[2])):
                item={"status":"UNEXPECTED_OUTPUT"}
            else:
                item=dict(status="OK",package=fields[0],version=fields[1],
                          dpkg_status=fields[2],installed=fields[2][1]=="i" and fields[2][2]==" ")
        # A nonzero dpkg-query exit is not proof of absence (e.g. unreadable DB).
        readings[package]=item
    count=sum(x["status"]=="OK" for x in readings.values())
    return ("ok" if count==len(readings) else "partial" if count else "failed",
            "ok" if count==len(readings) else "PACKAGE_QUERY_INCOMPLETE",
            {"packages":readings})


def package_plan(packages, capture):
    # Confirm exact names exist in the local APT cache before simulation.
    # This also avoids legacy apt regex / trailing +/- fallback on unknown names.
    for package in packages:
        code,raw=capture(("/usr/bin/apt-cache","policy","--",package))
        if code!="OK":
            return "failed","PACKAGE_CACHE_"+code,{}
        headers=[line for line in raw.splitlines() if line and not line[0].isspace()]
        if headers!=[package+":"] or not re.search(r"^  Candidate: "+VERSION+r"$",raw,re.M):
            return "failed","PACKAGE_CANDIDATE_UNAVAILABLE",{}
    # Simulate only, local package cache, no fetch/lock/write or caller options.
    code,raw=capture(("/usr/bin/apt-get","--simulate","--no-install-recommends",
                     "--no-remove","install","--",*packages),timeout=15)
    if code!="OK":
        return "failed","PACKAGE_PLAN_"+code,{}
    changes=[]
    pattern=re.compile(r"^(Inst|Conf|Remv|Purg) ("+PACKAGE+r")(?: \[("+VERSION+r")\])?(?: \(("+VERSION+r")(?: [^\r\n]*)?\))?(?: [^\r\n]*)?$")
    # APT C-locale action rows. Ignore explanatory text; require exactly one
    # summary matching all installation/upgrade/removal rows before reporting.
    summary=[]
    for line in raw.splitlines():
        if line.startswith(("Inst ","Conf ","Remv ","Purg ")):
            match=pattern.fullmatch(line)
            if not match:
                return "failed","PACKAGE_PLAN_UNRECOGNIZED",{}
            action,name,old,new=match.groups()
            if action in {"Inst","Conf"} and not new:
                return "failed","PACKAGE_PLAN_UNRECOGNIZED",{}
            changes.append(dict(action=action,package=name,old_version=old,new_version=new))
        else:
            match=re.fullmatch(r"(\d+) upgraded, (\d+) newly installed, (\d+) to remove and (\d+) not upgraded\.",line)
            if match:
                summary.append(tuple(map(int,match.groups())))
    if len(changes)>64 or len(summary)!=1:
        return "failed","PACKAGE_PLAN_UNRECOGNIZED",{}
    upgrades,new_installs,removals,_=summary[0]
    if (removals or upgrades!=sum(x["action"]=="Inst" and x["old_version"] is not None for x in changes)
            or new_installs!=sum(x["action"]=="Inst" and x["old_version"] is None for x in changes)
            or removals!=sum(x["action"] in {"Remv","Purg"} for x in changes)):
        return "failed","PACKAGE_PLAN_UNRECOGNIZED",{}
    # Dependencies, upgrades and configuration need independent owner review.
    data=dict(requested=packages,changes=changes,upgrades=upgrades,
              new_installs=new_installs,removals=removals,simulation_only=True,
              installation_authorized=False)
    data["plan_sha256"]=hashlib.sha256(json.dumps(data,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return "ok","PACKAGE_PLAN_REVIEW_REQUIRED",data


def journal_summary(service,capture):
    code,raw=capture(("/usr/bin/journalctl","--no-pager","--quiet","--boot=0",
        "--unit="+service,"--priority=warning","--lines=20","--output=json",
        "--output-fields=PRIORITY"),timeout=5)
    if code!="OK":
        return "failed","JOURNAL_"+code,{}
    counts={str(i):0 for i in range(5)}
    latest=None
    try:
        rows=raw.splitlines()
        if len(rows)>20:
            raise ValueError("too many rows")
        for line in rows:
            entry=json.loads(line)
            priority=entry["PRIORITY"]
            stamp=entry["__REALTIME_TIMESTAMP"]
            if priority not in counts or not isinstance(stamp,str) or not re.fullmatch(r"[0-9]{1,20}",stamp):
                raise ValueError("invalid journal fields")
            counts[priority]+=1
            latest=max(latest or 0,int(stamp))
    except (ValueError,TypeError,KeyError):
        return "failed","JOURNAL_UNRECOGNIZED",{}
    return "ok","JOURNAL_VISIBLE_METADATA_ONLY",dict(service=service,visible_entries=sum(counts.values()),
        priority_counts=counts,latest_realtime_us=latest,visibility="accessible_entries_only",
        max_entries=20,boot="current",max_priority=4)
