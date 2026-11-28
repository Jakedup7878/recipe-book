"""The weekly metrics email: what's counted in which week, and what gets sent."""

import datetime as dt
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import devtools  # noqa: E402

devtools.use_fake_aws("recipes-test")  # boto3 clients are created at import
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "metrics_report"))
import report  # noqa: E402

NOW = dt.datetime(2026, 11, 30, 14, 25, tzinfo=dt.timezone.utc)  # a Monday, 8:25 a.m. Central
THIS_WEEK, LAST_WEEK = report.weeks(NOW)


def ago(days, hours=0):
    return (THIS_WEEK[1] - dt.timedelta(days=days, hours=hours)).isoformat(timespec="seconds")


ITEMS = [
    {"pk": "RECIPE#1", "sk": "META", "createdAt": ago(1), "visibility": "public"},
    {"pk": "RECIPE#2", "sk": "META", "createdAt": ago(2), "visibility": "family"},
    {"pk": "RECIPE#3", "sk": "META", "createdAt": ago(3), "visibility": "draft"},
    {"pk": "RECIPE#4", "sk": "META", "createdAt": ago(9), "visibility": "public"},     # last week
    {"pk": "RECIPE#5", "sk": "META", "createdAt": ago(20), "visibility": "public"},    # older
    {"pk": "RECIPE#1", "sk": "COMMENT#0001", "createdAt": ago(0, 2)},
    {"pk": "RECIPE#1", "sk": "SHARE#fam1"},                                            # not a recipe
    {"pk": "FAMILY#fam1", "sk": "META", "createdAt": "2026-11-29T10:00:00"},          # no offset: UTC
    {"pk": "FAMILY#fam1", "sk": "MEMBER#u1", "createdAt": ago(1)},                     # not a family
    {"pk": "USER#u1", "sk": "PROFILE", "createdAt": ago(1)},                           # accounts come from Cognito
    {"pk": "RATE#x", "sk": "W#1"},
]


def test_weeks_end_on_the_hour_and_are_seven_days_long():
    assert THIS_WEEK == (dt.datetime(2026, 11, 23, 14, tzinfo=dt.timezone.utc),
                         dt.datetime(2026, 11, 30, 14, tzinfo=dt.timezone.utc))
    assert LAST_WEEK[1] == THIS_WEEK[0] and LAST_WEEK[1] - LAST_WEEK[0] == dt.timedelta(days=7)


def test_table_counts_by_kind_week_and_visibility():
    counts, new_recipes = report.table_counts(ITEMS, THIS_WEEK, LAST_WEEK)
    assert counts["recipes"] == {"this": 3, "last": 1, "total": 5}
    assert new_recipes == {"public": 1, "family": 1, "draft": 1}
    assert counts["families"] == {"this": 1, "total": 1}
    assert counts["comments"] == {"this": 1, "total": 1}


def test_change_wording():
    assert report.change(5, 2) == "up 3 from 2 last week"
    assert report.change(1, 4) == "down 3 from 4 last week"
    assert report.change(0, 0) == "same as last week"


class FakeTable:
    def __init__(self):
        self.calls = []

    def scan(self, **kwargs):
        self.calls.append(kwargs)
        if "ExclusiveStartKey" not in kwargs:  # two pages
            return {"Items": ITEMS[:4], "LastEvaluatedKey": {"pk": "x"}}
        return {"Items": ITEMS[4:]}


class FakeCognito:
    def __init__(self):
        self.kwargs = None

    def get_paginator(self, name):
        assert name == "list_users"
        return self

    def paginate(self, **kwargs):
        self.kwargs = kwargs
        created = [THIS_WEEK[1] - dt.timedelta(days=d) for d in (1, 2, 10)]
        return [{"Users": [
            {"UserCreateDate": created[0], "UserStatus": "CONFIRMED"},
            {"UserCreateDate": created[1], "UserStatus": "UNCONFIRMED"},
        ]}, {"Users": [{"UserCreateDate": created[2], "UserStatus": "CONFIRMED"}]}]


class FakeLogs:
    def __init__(self):
        self.queries = []

    def start_query(self, **kwargs):
        self.queries.append(kwargs)
        return {"queryId": str(len(self.queries))}

    def get_query_results(self, queryId):
        if queryId == "1":
            return {"status": "Complete", "results": [[{"field": "visitors", "value": "12"},
                                                       {"field": "requests", "value": "340"}]]}
        return {"status": "Complete", "results": []}  # no logs that week


class FakeSES:
    def __init__(self):
        self.sent = []

    def send_email(self, **kwargs):
        self.sent.append(kwargs)


class FakeSSM:
    def get_parameter(self, Name):
        assert Name == "/test/report-to"
        return {"Parameter": {"Value": "owner@inbox.example\n"}}


@pytest.fixture
def run(monkeypatch):
    fakes = {"TABLE": FakeTable(), "COGNITO": FakeCognito(), "LOGS": FakeLogs(), "SES": FakeSES(), "SSM": FakeSSM()}
    for name, fake in fakes.items():
        monkeypatch.setattr(report, name, fake)
    monkeypatch.setattr(report, "now", lambda: NOW)
    for key, value in {"USER_POOL_ID": "pool", "ACCESS_LOG_GROUP": "access-logs", "FROM_ADDRESS": "reports@example.com",
                       "REPLY_TO_ADDRESS": "support@example.com", "REPORT_TO_PARAMETER": "/test/report-to"}.items():
        monkeypatch.setenv(key, value)
    return fakes


def test_handler_sends_one_report_with_this_weeks_numbers(run):
    result = report.handler({}, None)
    [sent] = run["SES"].sent
    assert sent["Destination"] == {"ToAddresses": ["owner@inbox.example"]}
    assert sent["FromEmailAddress"] == "reports@example.com" and sent["ReplyToAddresses"] == ["support@example.com"]
    subject = sent["Content"]["Simple"]["Subject"]["Data"]
    assert subject == result["subject"] == ("Family Foodie Book this week: 12 visitors, "
                                            "2 new accounts, 3 new recipes")
    text = sent["Content"]["Simple"]["Body"]["Text"]["Data"]
    assert "Visitors: 12 (up 12 from 0 last week). 340 requests to the site's API" in text
    assert "New accounts: 2 (up 1 from 1 last week). Total: 3. 1 not yet confirmed" in text
    assert "New recipes: 3 (up 2 from 1 last week). Total: 5. 1 public, 1 family, 1 draft" in text
    assert "New families: 1 (up 1 from 0 last week). Total: 1" in text
    assert "<table" in sent["Content"]["Simple"]["Body"]["Html"]["Data"]


def test_handler_reads_only_dates_and_totals(run):
    report.handler({}, None)
    assert run["COGNITO"].kwargs == {"UserPoolId": "pool", "AttributesToGet": []}  # no emails
    assert len(run["TABLE"].calls) == 2  # followed the second page
    assert all(set(call["ExpressionAttributeNames"].values()) == {"pk", "sk", "createdAt", "visibility"}
               for call in run["TABLE"].calls)
    this_query, last_query = run["LOGS"].queries
    assert this_query["logGroupName"] == "access-logs"
    assert this_query["startTime"] == int(THIS_WEEK[0].timestamp())
    assert last_query["endTime"] == int(LAST_WEEK[1].timestamp()) - 1
    assert "count_distinct(ip)" in this_query["queryString"]


def test_a_failed_logs_query_stops_the_report(run, monkeypatch):
    monkeypatch.setattr(run["LOGS"], "get_query_results", lambda queryId: {"status": "Failed"})
    with pytest.raises(RuntimeError):
        report.handler({}, None)
    assert run["SES"].sent == []
