"""mcp/bob-calendar-mcp against a throwaway Exchange server in memory: real curl, real SOAP, one invented calendar."""
import base64
import json
import os
import re
import struct
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

SCRIPT = Path(__file__).parents[1] / "mcp" / "bob-calendar-mcp"
T, M = "{http://schemas.microsoft.com/exchange/services/2006/types}", "{http://schemas.microsoft.com/exchange/services/2006/messages}"
LA = ZoneInfo("America/Los_Angeles")
DAY = (datetime.now(LA) + timedelta(days=20)).date()


def at(h, m=0, d=0):
    return datetime(DAY.year, DAY.month, DAY.day, h, m, tzinfo=LA) + timedelta(days=d)


def iso(d):
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def cal(tmp_path):
    ev, reqs, opt = {}, [], {"drift": 0, "code": 200}

    def add(title, s, e, **k):
        i = f"AAMk{len(ev)}+/="
        ev[i] = {"Subject": title, "Start": iso(s), "End": iso(e), "IsAllDayEvent": "false", "Location": "", "CalendarItemType": "Single",
                 "IsMeeting": "false", "MyResponseType": "Organizer", "Sensitivity": "Normal", "Organizer": "damon@example.com", "Categories": "", "ck": "ck1", **k}
        return i

    def xml(i):
        v = ev[i]
        cats = f"<t:Categories><t:String>{v['Categories']}</t:String></t:Categories>" if v["Categories"] else ""
        return (f'<t:CalendarItem><t:ItemId Id="{i}" ChangeKey="{v["ck"]}"/>' + cats + "".join(f"<t:{k}>{v[k]}</t:{k}>" for k in
                ("Subject", "Sensitivity", "Start", "End", "IsAllDayEvent", "Location", "IsMeeting", "CalendarItemType", "MyResponseType"))
                + f"<t:Organizer><t:Mailbox><t:EmailAddress>{v['Organizer']}</t:EmailAddress></t:Mailbox></t:Organizer></t:CalendarItem>")

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a): pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["content-length"])).decode()
            tok = base64.b64decode(self.headers.get("authorization", "NTLM ").split()[1:][0] if len(self.headers.get("authorization", "").split()) > 1 else "")
            if tok[8:12] != b"\x03\0\0\0":  # NTLM: the first request is empty and gets a challenge
                ch = b"NTLMSSP\0" + struct.pack("<IHHIIQQHHI", 2, 0, 0, 48, 0x00008201, 0x1122334455667788, 0, 0, 0, 48)
                self.send_response(401); self.send_header("www-authenticate", "NTLM " + base64.b64encode(ch).decode())
                self.send_header("content-length", "0"); self.end_headers(); return
            reqs.append(raw)
            if os.environ.get("EWS_CAPTURE"):
                n = len(os.listdir(os.environ["EWS_CAPTURE"]))
                (Path(os.environ["EWS_CAPTURE"]) / f"{n}.xml").write_text(raw)
            op = next(iter(ET.fromstring(raw).find("{http://schemas.xmlsoap.org/soap/envelope/}Body")))
            name, out, cls, extra = op.tag.split("}")[1], "", "Success", "<m:ResponseCode>NoError</m:ResponseCode>"
            f = lambda n: next((x.text or "" for x in op.iter(f"{T}{n}")), None)  # noqa: E731
            if name == "FindItem":
                v = op.find(f"{M}CalendarView")
                hits = [i for i, e in ev.items() if e["Start"] < v.get("EndDate") and e["End"] > v.get("StartDate")]
                out = f'<m:RootFolder><t:Items>{"".join(map(xml, hits))}</t:Items></m:RootFolder>'
            elif name == "GetItem":
                out = f"<m:Items>{xml(next(op.iter(f'{T}ItemId')).get('Id'))}</m:Items>"
            elif name == "CreateItem":
                assert op.get("SendMeetingInvitations") == "SendToNone"
                s = datetime.fromisoformat(f("Start").replace("Z", "+00:00")) + timedelta(hours=opt["drift"])
                i = add(f("Subject").replace("&", "&amp;").replace("<", "&lt;"), s, datetime.fromisoformat(f("End").replace("Z", "+00:00")),
                        IsAllDayEvent=f("IsAllDayEvent"), Location=f("Location") or "")
                out = f'<m:Items><t:CalendarItem><t:ItemId Id="{i}" ChangeKey="ck1"/></t:CalendarItem></m:Items>'
            elif name == "UpdateItem":
                assert op.get("SendMeetingInvitationsOrCancellations") == "SendToNone"
                i = next(op.iter(f"{T}ItemId"))
                if opt.get("conflict"):
                    cls, extra = "Error", "<m:MessageText>The change key is old.</m:MessageText><m:ResponseCode>ErrorIrresolvableConflict</m:ResponseCode>"
                else:
                    for k in ("Subject", "Start", "End"):
                        if f(k) is not None:
                            ev[i.get("Id")][k] = f(k)
            body = (f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" xmlns:t="{T[1:-1]}" xmlns:m="{M[1:-1]}"><s:Body><m:{name}Response><m:ResponseMessages>'
                    f'<m:{name}ResponseMessage ResponseClass="{cls}">{extra}{out}</m:{name}ResponseMessage></m:ResponseMessages></m:{name}Response></s:Body></s:Envelope>').encode()
            self.send_response(opt["code"]); self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body)

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    (tmp_path / "c.json").write_text(json.dumps({"url": f"http://127.0.0.1:{s.server_address[1]}/ews", "user": "damon@example.com", "password": 'p"w\\d', "work_words": ["work", "acme"]}))

    def call(name, **a):
        r = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": a}}) + "\n",
                           capture_output=True, text=True, timeout=60, env={"PATH": os.environ["PATH"], "BOB_CALENDAR_CONFIG": str(tmp_path / "c.json")})
        d = json.loads(r.stdout)["result"]
        t = d["content"][0]["text"]
        return t if d.get("isError") else json.loads(t)
    call.ev, call.reqs, call.add, call.opt = ev, reqs, add, opt
    call.writes = lambda: [r for r in reqs if "CreateItem" in r or "UpdateItem" in r]
    yield call
    s.shutdown()


def test_add_says_what_was_saved(cal):
    r = cal("calendar_add", title="Dentist & <x-ray>", start=f"{DAY}T10:00", place="Main St")
    e = next(iter(cal.ev.values()))
    assert (e["Start"], e["End"], e["Location"]) == (iso(at(10)), iso(at(11)), "Main St")
    assert r["saved"] == "added" and r["when"].startswith(f"{DAY:%A}, {DAY:%B} {DAY.day}") and r["when"].endswith("10 AM to 11 AM") and r["when"] in r["say"]


def test_all_day_and_several_days(cal):
    assert cal("calendar_add", title="Trip", start=str(DAY), end=str(DAY + timedelta(days=2)))["when"].count("until") == 1
    e = next(iter(cal.ev.values()))
    assert e["IsAllDayEvent"] == "true" and (e["Start"], e["End"]) == (iso(at(0)), iso(at(0, d=3)))


def test_same_event_twice_is_added_once_and_overlaps_are_told(cal):
    cal("calendar_add", title="Dentist", start=f"{DAY}T10:00")
    assert "already there" in cal("calendar_add", title="dentist", start=f"{DAY}T10:00")["saved"] and len(cal.ev) == 1
    assert cal("calendar_add", title="Lunch", start=f"{DAY}T10:30")["same_time"][0].startswith("Dentist")


def test_move_keeps_the_length_and_rename_keeps_the_time(cal):
    cal.add("Haircut", at(9), at(9, 45))
    i = cal("calendar_list", **{"from": str(DAY), "to": str(DAY)})["events"][0]["id"]
    assert cal("calendar_change", id=i, start=f"{DAY}T14:00")["when"].endswith("2 PM to 2:45 PM")
    r = cal("calendar_change", id=i, title="Barber")
    e = next(iter(cal.ev.values()))
    assert r["saved"].startswith("changed; before: Haircut") and (e["Subject"], e["Start"], e["End"]) == ("Barber", iso(at(14)), iso(at(14, 45)))


@pytest.mark.parametrize("k,why", [({"IsMeeting": "true"}, "other people"), ({"MyResponseType": "Accept"}, "other people"), ({"Organizer": "sam@acme.com"}, "other people"),
                                   ({"CalendarItemType": "Occurrence"}, "repeating"), ({"Categories": "Work"}, "work"), ({"Location": "Acme HQ"}, "work")])
def test_meetings_series_and_work_need_an_ok(cal, k, why):
    cal.add("Review", at(9), at(10), **k)
    x = cal("calendar_list", **{"from": str(DAY), "to": str(DAY)})["events"][0]
    r = cal("calendar_change", id=x["id"], start=f"{DAY}T14:00")
    assert why in x["change_needs_ok"] and r.startswith("APPROVAL NEEDED") and why in r and not cal.writes()


@pytest.mark.parametrize("a", [{"title": ""}, {"title": "x", "start": "tomorrow at 5"}, {"title": "x", "start": "2020-01-01T10:00"}, {"title": "Sync sam@x.com"},
                               {"title": "x", "end": "2020-01-01T10:00"}, {"title": "x", "end": str(DAY)}, {"title": "x" * 300}])
def test_unclear_or_odd_adds_change_nothing(cal, a):
    assert isinstance(cal("calendar_add", **{"start": f"{DAY}T10:00", **a}), str) and not cal.writes()


def test_an_hour_that_does_not_exist(cal):
    y = datetime.now(LA).year + 1
    d = next(datetime(y, 3, k) for k in range(8, 15) if datetime(y, 3, k).weekday() == 6)
    assert "clocks change" in cal("calendar_add", title="x", start=f"{d:%Y-%m-%d}T02:30")


def test_no_delete_and_no_guessing_ids(cal):
    cal.add("Haircut", at(9), at(10))
    names = json.loads(subprocess.run([sys.executable, str(SCRIPT)], input='{"id":1,"method":"tools/list"}\n', capture_output=True, text=True).stdout)["result"]["tools"]
    assert [t["name"] for t in names] == ["calendar_list", "calendar_add", "calendar_change"] and not re.search("attendee|invite.*param|delete", json.dumps([t["inputSchema"] for t in names]))
    for i in ("", "AAMk0+/=", "0123456789"):
        assert isinstance(cal("calendar_change", id=i, title="x"), str)
    assert not cal.writes() and all("DeleteItem" not in r and "Attendee" not in r for r in cal.reqs)


def test_a_private_event_has_no_name(cal):
    cal.add("Secret", at(9), at(10), Sensitivity="Private")
    assert "Secret" not in json.dumps(cal("calendar_list", **{"from": str(DAY), "to": str(DAY)}))


def test_failure_and_difference_are_never_reported_as_saved(cal):
    cal.opt["drift"] = 1
    assert "DIFFERENCE" in cal("calendar_add", title="Dentist", start=f"{DAY}T10:00")["saved"]
    cal.add("Haircut", at(15), at(16))
    i = cal("calendar_list", words="haircut", **{"from": str(DAY), "to": str(DAY)})["events"][0]["id"]
    cal.opt["conflict"] = True
    assert "refused" in cal("calendar_change", id=i, title="Barber") and cal.ev and "Barber" not in str(cal.ev)
    cal.opt["code"] = 401
    assert "not known to be saved" in cal("calendar_add", title="x", start=f"{DAY}T18:00")
