"""Emails the owner a weekly summary: visitors, new accounts, recipes, families and comments.

EventBridge Scheduler runs this every Monday morning (see infra/recipe_stack.py); it can
also be run by hand. It compares the 7 days before the run with the 7 days before that.
Only totals are read and sent: nothing about any one person leaves AWS.

- Visitors: distinct IP addresses in the API's access logs (kept 30 days). Nearly every
  page load calls the API, and crawlers that don't run JavaScript don't. A shared network
  counts once and a phone changing networks can count twice, so it's an estimate.
- Accounts: Cognito users by creation date, read without their attributes (no emails).
- Recipes, families, comments: the table's createdAt. A draft that's shared later counts
  as new again when it's shared, because sharing restarts its date.
"""

import datetime as dt
import html
import os
import time
from collections import Counter

import boto3

TABLE = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
COGNITO = boto3.client("cognito-idp")
LOGS = boto3.client("logs")
SES = boto3.client("sesv2")
SSM = boto3.client("ssm")

WEEK = dt.timedelta(days=7)
QUERY_SECONDS = 60  # Logs Insights usually answers in a few seconds


def weeks(now):
    """(start, end) of the 7 days up to `now` (on the hour), and of the 7 days before."""
    end = now.astimezone(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    return (end - WEEK, end), (end - 2 * WEEK, end - WEEK)


def which_week(when, this_week, last_week):
    if when.tzinfo is None:  # the API writes UTC with an offset; be safe with anything older
        when = when.replace(tzinfo=dt.timezone.utc)
    if this_week[0] <= when < this_week[1]:
        return "this"
    if last_week[0] <= when < last_week[1]:
        return "last"
    return None


def kind(item):
    pk, sk = item["pk"], item["sk"]
    if pk.startswith("RECIPE#"):
        return "recipes" if sk == "META" else "comments" if sk.startswith("COMMENT#") else None
    if pk.startswith("FAMILY#") and sk == "META":
        return "families"
    return None


def table_items():
    kwargs = {"ProjectionExpression": "#pk, #sk, #created, #visibility",
              "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk", "#created": "createdAt",
                                           "#visibility": "visibility"}}
    while True:
        page = TABLE.scan(**kwargs)
        yield from page["Items"]
        if "LastEvaluatedKey" not in page:
            return
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def table_counts(items, this_week, last_week):
    counts = {name: Counter() for name in ("recipes", "families", "comments")}
    new_recipes = Counter()  # this week's, by visibility
    for item in items:
        name = kind(item)
        if not name:
            continue
        counts[name]["total"] += 1
        created = item.get("createdAt")
        week = created and which_week(dt.datetime.fromisoformat(created), this_week, last_week)
        if week:
            counts[name][week] += 1
            if name == "recipes" and week == "this":
                new_recipes[item.get("visibility", "public")] += 1
    return counts, new_recipes


def account_counts(this_week, last_week):
    counts = Counter()
    pages = COGNITO.get_paginator("list_users").paginate(
        UserPoolId=os.environ["USER_POOL_ID"], AttributesToGet=[])  # dates and status only
    for page in pages:
        for user in page["Users"]:
            counts["total"] += 1
            week = which_week(user["UserCreateDate"], this_week, last_week)
            if week:
                counts[week] += 1
                if week == "this" and user.get("UserStatus") != "CONFIRMED":
                    counts["unconfirmed"] += 1
    return counts


def visitor_counts(week):
    """Distinct IP addresses and requests in the API access logs during `week`."""
    start, end = week
    query = LOGS.start_query(
        logGroupName=os.environ["ACCESS_LOG_GROUP"],
        startTime=int(start.timestamp()), endTime=int(end.timestamp()) - 1,
        queryString="stats count_distinct(ip) as visitors, count(*) as requests",
    )
    deadline = time.monotonic() + QUERY_SECONDS
    while True:
        result = LOGS.get_query_results(queryId=query["queryId"])
        if result["status"] not in ("Scheduled", "Running"):
            break
        if time.monotonic() > deadline:
            raise TimeoutError("The Logs Insights query didn't finish in time")
        time.sleep(1)
    if result["status"] != "Complete":
        raise RuntimeError(f"Logs Insights query ended as {result['status']}")
    row = {field["field"]: field["value"] for field in (result["results"] or [[]])[0]}
    return {"visitors": int(float(row.get("visitors", 0))), "requests": int(float(row.get("requests", 0)))}


def change(this, last):
    if this == last:
        return "same as last week"
    return f"{'up' if this > last else 'down'} {abs(this - last)} from {last} last week"


def build(this_week, visits, last_visits, accounts, counts, new_recipes):
    """(subject, text, html) for the report."""
    recipe_kinds = ", ".join(f"{new_recipes[v]} {v}" for v in ("public", "family", "draft") if new_recipes[v])
    unconfirmed = f"{accounts['unconfirmed']} not yet confirmed" if accounts["unconfirmed"] else ""
    rows = [
        ("Visitors", visits["visitors"], last_visits["visitors"], None,
         f"{visits['requests']} requests to the site's API"),
        ("New accounts", accounts["this"], accounts["last"], accounts["total"], unconfirmed),
        ("New recipes", counts["recipes"]["this"], counts["recipes"]["last"], counts["recipes"]["total"], recipe_kinds),
        ("New families", counts["families"]["this"], counts["families"]["last"], counts["families"]["total"], ""),
        ("New comments", counts["comments"]["this"], counts["comments"]["last"], counts["comments"]["total"], ""),
    ]
    period = f"{this_week[0]:%a %b %d} to {this_week[1]:%a %b %d, %Y} (UTC)"
    subject = (f"Family Foodie Book this week: {visits['visitors']} visitors, "
               f"{accounts['this']} new accounts, {counts['recipes']['this']} new recipes")
    footnote = ("Visitors are distinct IP addresses that used the site, so they're an estimate. "
                "Totals are as of now; deleted items aren't counted.")

    text = [f"Family Foodie Book, {period}", ""]
    for label, this, last, total, note in rows:
        line = f"{label}: {this} ({change(this, last)})"
        line += f". Total: {total}" if total is not None else ""
        text.append(line + (f". {note}" if note else ""))
    text += ["", footnote]

    cells = "".join(
        f"<tr><td style='padding:4px 12px 4px 0'>{html.escape(label)}</td>"
        f"<td style='padding:4px 12px;text-align:right'><b>{this}</b></td>"
        f"<td style='padding:4px 12px;color:#555'>{html.escape(change(this, last))}</td>"
        f"<td style='padding:4px 12px;text-align:right;color:#555'>{'' if total is None else total}</td>"
        f"<td style='padding:4px 0 4px 12px;color:#555'>{html.escape(note)}</td></tr>"
        for label, this, last, total, note in rows)
    body = (f"<p>Family Foodie Book, {html.escape(period)}</p>"
            "<table style='border-collapse:collapse;font-family:sans-serif;font-size:14px'>"
            "<tr style='text-align:left'><th></th><th style='padding:4px 12px'>This week</th>"
            "<th style='padding:4px 12px'>Change</th><th style='padding:4px 12px'>Total</th><th></th></tr>"
            f"{cells}</table><p style='color:#555;font-size:12px'>{html.escape(footnote)}</p>")
    return subject, "\n".join(text), body


def now():
    return dt.datetime.now(dt.timezone.utc)


def handler(event, context):
    this_week, last_week = weeks(now())
    counts, new_recipes = table_counts(table_items(), this_week, last_week)
    subject, text, body = build(this_week, visitor_counts(this_week), visitor_counts(last_week),
                                account_counts(this_week, last_week), counts, new_recipes)
    report_to = SSM.get_parameter(Name=os.environ["REPORT_TO_PARAMETER"])["Parameter"]["Value"].strip()
    SES.send_email(
        FromEmailAddress=os.environ["FROM_ADDRESS"],
        ReplyToAddresses=[os.environ["REPLY_TO_ADDRESS"]],
        Destination={"ToAddresses": [report_to]},
        Content={"Simple": {"Subject": {"Data": subject},
                            "Body": {"Text": {"Data": text}, "Html": {"Data": body}}}},
    )
    print(subject)  # totals only
    return {"subject": subject}
