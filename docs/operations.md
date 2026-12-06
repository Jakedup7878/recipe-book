# Operations: build, run, test, deploy

Commands are for **Windows PowerShell** from the repository folder, unless noted. The AWS CLI profile is `recipe-book` and the Region is `us-east-2`.

## 1. One-time setup on a new computer

You need:

| Tool | Version | Why |
|---|---|---|
| Python | 3.13 | Same as the Lambda runtime |
| Node.js | 24 | Runs the CDK command-line tool, and the frontend syntax-check test |
| AWS CLI | v2 | Deploying, approvals, checks |
| Git | any recent | Pushing to GitHub, which starts the pipeline |

Steps:

1. **Sign in to AWS**: `aws login --profile recipe-book`. It opens a browser. Sessions expire; when a command says your credentials expired, run it again.
2. **Create the Python environment** (in `infra`):
   - `python -m venv infra\.venv`
   - `infra\.venv\Scripts\python.exe -m pip install -r infra\requirements.txt -r backend\requirements-dev.txt`
3. **Install the pinned CDK command-line tool**: `cd infra; npm ci`.
4. **Bootstrap CDK** (only once per AWS account and Region; already done for this project): `npx cdk bootstrap aws://202518310652/us-east-2 --profile recipe-book`.

## 2. Run the app locally

```
infra\.venv\Scripts\python.exe backend\local_dev.py
```

- Open **http://127.0.0.1:8001** for the site, or **/docs** for the API's interactive page.
- **First run:** creates the test accounts (alice, bob, carol; the passwords are printed in the terminal), sample recipes, and two families.
- **Sign-up and reset codes** are printed in the terminal; no email is sent.
- **Data** is saved in `backend\.localdata\` and survives restarts. Use `--reset` to start over and `--empty` for a first run without sample data.
- **A different port:** set `$env:PORT = "8002"` first.
- **Photos locally:** upload them from the recipe form as usual; they're saved under `backend\.localdata\media\`. The photo check runs in the same process with no Rekognition, and **an image narrower than 50 pixels is treated as rejected**, so make a tiny image to see the "This photo isn't allowed" path.
- **Content rules locally:** there's no guardrail, so a stand-in flags test words instead: `testhate`, `testinsult`, `testsexual`, `testviolence`, `testcrime`, `testswear`. Put one in a public recipe to see a refusal. Links are checked the same way as live.
- **In the Claude desktop app**, the `recipe-book-local` entry in `.claude/launch.json` starts the same server in the preview pane.

## 3. Run the tests

```
infra\.venv\Scripts\python.exe -m pytest backend/tests infra/tests -q
```

There are 121 tests: API behavior, route parity between the gateway and FastAPI, frontend checks, the local dev server, the support@ mail forwarder, the weekly metrics email, and both CDK stacks. The pipeline runs the same command; Node.js must be installed or the two JavaScript syntax checks are skipped.

### Security scans

The pipeline's Test stage also runs two scanners after the tests. Either one failing stops the run before the approval step. Run them locally the same way:

```
infra\.venv\Scripts\python.exe -m pip_audit -r backend/recipe_api/requirements.txt --progress-spinner off
infra\.venv\Scripts\python.exe -m bandit -r backend/recipe_api backend/mail_forwarder backend/metrics_report -q --severity-level medium
```

(Install them first with `infra\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt`.)

- **pip-audit** resolves the Lambda's packages (FastAPI, Mangum, pydantic, and everything they pull in) the same way the Lambda build does, and looks each one up in the public vulnerability databases. It needs internet access.
- **bandit** reads the Python that runs in AWS (`backend/recipe_api`, `backend/mail_forwarder`, `backend/metrics_report`) for risky patterns such as shell calls, `eval` or weak hashing. The build fails on medium and high findings. Low findings, mostly noise like an empty `except`, are not checked.
- Both were clean when they were added on 2026-10-29. So a failure always means something new: a newly published vulnerability, or a new risky pattern in the code.

**When pip-audit fails:**
1. Read the advisory it names (`GHSA-…` or `PYSEC-…`), and the version that fixes it.
2. Raise that package's version, in `backend/recipe_api/requirements.txt` if it's listed there. If it's a package that FastAPI or pydantic pulls in, raise FastAPI or pydantic to a release that requires the fixed version. Run the tests, and ship it.
3. Only if no fix exists yet and the advisory doesn't affect how this app uses the package, accept it temporarily. Add `--ignore-vuln <ID>` to the command in `pipeline/buildspec-test.yml`, with a comment saying why and the date to look again. Never remove the scan instead; `infra/tests/test_pipeline_stack.py` fails if the scan is removed or made to always pass.

**When bandit fails:** fix the code it points at. If the finding is a false positive, add `# nosec B<number>` on that line, with a short reason after it, so a reviewer can see why.

## 4. Deploy (the normal way: through the pipeline)

1. **Commit and push to `main`.** The push starts the `recipe-book` pipeline automatically.
2. **Test** runs the suite. **Synth** builds the templates and prints `cdk diff`.
3. **Review the diff.** CodePipeline console → `recipe-book` → Synth stage → *SynthAndDiff* → *View logs*. Look at what changes. For example, a front-end-only change should show only the `DeploySite` asset changing. Be wary of anything that **destroys** or **replaces** a resource.
4. **Approve** in the console (Approve stage → *Review* → *Approve*). The Deploy stage then deploys the exact templates you reviewed.
5. **Check the live site.** CloudFront's cache is cleared automatically; if the browser shows an old version, hard-refresh.

**Pipeline tips:**
- Runs are **queued**. If an unwanted run is sitting at the approval step, newer pushes wait behind it. Stop the unwanted run (*Stop execution → Abandon*) or reject its approval.
- If a run fails, open the failed stage's CodeBuild log. Test failures appear in the *Reports* tab too.
- Changes to `infra/pipeline_stack.py` aren't deployed by the pipeline. Deploy them by hand: `cd infra; npx cdk deploy RecipeBookPipeline --profile recipe-book`.

### The installable app (service worker)

The site is installable (Android, iPhone, desktop Chrome and Edge), and `frontend/sw.js` keeps copies of its files for offline use.
- **Deploys reach installed apps by themselves.** The worker goes to the network first, so the next time an app opens online it gets the new files. Nothing needs bumping for ordinary changes.
- **Adding a file to `frontend/`?** Add it to `SHELL` in `sw.js`. `test_service_worker_saves_every_file_the_app_needs` fails until you do.
- **Removing a file from `SHELL`?** Also change `CACHE` (`foodie-shell-v1` → `v2`) so old copies are deleted.
- **Testing it locally:** run the app, then in Chrome open DevTools → *Application*:
  - *Service workers*: is it running? *Offline* simulates no connection.
  - *Cache storage*: what's saved.
  - *Manifest*: why the site is or isn't installable.

  Service workers need HTTPS, except on `localhost`, which is why the local server works.
- **Install it on a phone:** Android Chrome → menu → *Install app* (or the footer's *Install the app*). iPhone Safari → Share → *Add to Home Screen*.

### Adding a cookbook style or a font

The styles live in `frontend/styles/`, one file each (see `docs/files.md`). To add one, say `notebook`:
1. **Name it everywhere it's checked.** Add `"notebook"` to `STYLES` in `frontend/theme.js` and to `Preferences.style` in `backend/recipe_api/main.py`. `test_cookbook_style_is_saved_with_the_other_preferences` fails until both lists match.
2. **Write `frontend/styles/notebook.css`**, starting from a copy of the closest style. Every rule that styles the page starts with `html[data-style="notebook"]`. Set the paper colors as plain hex (`--bg`, `--surface`, `--surface-2`, `--text`, `--muted`, `--border`), and put decorations under `[data-decorations="on"]`.
3. **Link it** in `index.html`, `privacy.html` and `terms.html` after the other style files, and add it to `SHELL` in `sw.js`. `test_frontend.py` fails until you do.
4. **Give it a tile:** a name and a one-line description in `STYLE_NAMES` (`appearanceView` in `app.js`), and a `.style-swatch[data-swatch="notebook"]` preview at the end of its file.
5. **Check it in the browser:** every season, light and dark, Large text and 375 px wide (no sideways scrolling), decorations off, and "Modern sans" headings. Measure contrast: text and muted text at least 4.5:1 on `--bg` and `--surface`, and the season's `--accent` and `--family` at least 4.5:1 on `--surface`.
6. **Check Legacy is unchanged**: compare Home, a recipe, a form and Appearance in Legacy before and after, in fall light and winter dark. When the styles were built this was done with a layout fingerprint, a hash of every visible box's position, size, font and colors, measured right after a fresh reload with transitions turned off (a background tab can catch colors mid-fade).

To add a **font**:
- Use a `.woff2` file (Latin subset) from a source whose license allows self-hosting, and put it in `frontend/fonts/` with the license file beside it.
- Declare it with `@font-face` (and `font-display: swap`) in the style file that uses it. Browsers then download it only when text uses it.
- Don't add it to `SHELL`: `sw.js` saves fonts the first time they're used.
- Add the file, its size and its license to `test_fonts_are_the_approved_files_with_their_licenses`.
- Mention it in the Privacy Policy only if it's loaded from another site. It shouldn't be: the CSP blocks that.

### Content rules (the guardrail)

Recipes, comments and display names are checked by the `RecipeBook-content` Bedrock guardrail before they're saved (see [architecture.md §4](architecture.md#4-security-model)).

- **Strengths** are in `GUARDRAIL_FILTERS` in `infra/recipe_stack.py` (`LOW`, `MEDIUM` or `HIGH`). `test_content_guardrail_stays_in_the_region_and_only_the_api_uses_it` pins them, so a change is deliberate.
- **Try new settings before shipping them.** On 2026-11-27 the current settings were tried on a temporary guardrail:
  - 22 cooking phrases ("kill the heat", "butcher the chicken", "stab the potatoes", "moonshine cherries", "slaughterhouse-style burgers"…): all passed;
  - 7 harmful samples (insult, hate, threat, two crime, profanity, sexual): all blocked;
  - every live recipe and display name: all passed.

  To repeat it, create a guardrail with the new strengths (`aws bedrock create-guardrail`, classic tier), run text through `aws bedrock-runtime apply-guardrail --source INPUT`, and delete it. It costs nothing to create; checks cost about $0.15 per 1,000 text units of 1,000 characters.
- **Watch for ordinary recipes being refused.** The API logs `Content refused (public): VIOLENCE`, the rule but never the text. Search the `RecipeBook-ApiFunctionLogs…` log group for `Content refused`. If someone reports a refusal of ordinary text, lower that rule's strength one step, try it as above, and ship it.
- **"We couldn't check this"** means the guardrail call failed (logged as `Content check unavailable`). Public text is refused until it works again; family text is saved unchecked.

### Recipe photos

- **Where they live:** the private `MediaBucket` (find its name in the stack's resources). Uploads land under `photos/<userId>/<photoId>/full` and `thumb`; once a photo passes the check, the exact bytes that were checked are copied to `checked/<userId>/<photoId>/full` and `thumb` and the uploads are deleted. Only the uploader is ever shown a `photos/` file (their own preview while it's checked); everyone else gets only `checked/` files, which no upload link can write. The bucket is **RETAINed**: `cdk destroy` leaves it, with everyone's photos, and a later deploy makes a new one. Delete it by hand (empty it first) only if you really want the photos gone.
- **Cleanup is automatic.** A photo that never reaches a recipe is tagged `state=unattached` (uploads and checked copies alike), and a lifecycle rule deletes it after 2 days; its `PHOTO` item expires by TTL at the same time. Photos on a recipe are kept until the step or recipe is deleted. An upload link stays usable for 5 minutes, so someone can upload again with it after the check: the check then deletes that file without sending it to Rekognition, and a late thumbnail is never shown and expires by its tag.
- **The check:** the `PhotoCheck` Lambda calls Rekognition `DetectModerationLabels` on both images (minimum confidence 80). An image Rekognition can't read (bad format, too large) is rejected. Its logs are in the `PhotoCheck` log group (one month). A failed check never shows the photo.
- **The alarm:** `PhotoCheckErrors` (CloudWatch → Alarms, us-east-2) goes to *In alarm* when the check fails at least once in 5 minutes. It has no notification attached, so look at it when someone reports a photo stuck on "Checking…", and now and then. If it's in alarm, read the `PhotoCheck` log group for the error, then see the "Checking…" row in §9.
- **Existing photos:** none. The feature wasn't live before the checked-copy design, so there's nothing to copy or migrate.
- **Cost.** Storage in S3, two Rekognition image checks per photo, and one short Lambda run per photo. Uploads are limited to 30 per account per hour. At family scale expect cents; the cost that keeps growing is stored photos, since they don't expire once attached. See the Rekognition and S3 pricing pages for current rates.
- **Rekognition availability** is confirmed only once you sign in to the plan. If it isn't available, `detect_labels()` in `backend/photo_check/check.py` and its IAM statement in `infra/recipe_stack.py` are the only things to change (the Bedrock guardrail is the fallback).

### Changing the database (indexes and keys)

The table holds real data and is RETAINed, so table changes need more care than code changes.

**Adding an index takes two deploys:** the index first, then the code that reads it.
1. **First push: the index only.** Add it in `infra/recipe_stack.py`, and in `backend/devtools.py` so the tests' table matches; `infra/tests/test_recipe_stack_data.py` lists the expected indexes. Review the diff: the table should show `[~]` (changed in place), never a replacement. Approve.
2. **Wait until the index is `ACTIVE`.** CloudFormation reports success while DynamoDB is still filling the index with existing items ("backfilling"), and until that finishes, any query on it fails. Check with:

   ```bash
   aws dynamodb describe-table --table-name RecipeBook-TableCD117FA1-F6S0IFRUF779 --query "Table.GlobalSecondaryIndexes[].[IndexName,IndexStatus,Backfilling]" --profile recipe-book --region us-east-2
   ```

   It's ready when the index shows `ACTIVE` with no `Backfilling` value. That took about 7 minutes for 4 recipes; it takes longer as the table grows.
3. **Second push: the code that queries it.**

Why: on 2026-10-27 the `byAuthor` index and the "My recipes" code shipped in one deploy. For about 7 minutes, My recipes returned errors ("Cannot read from backfilling global secondary index") until the index was ready.

**Other rules:**
- **One index added or removed per deploy.** That's a CloudFormation limit for this table type.
- **Removing an index is the reverse order:** first ship code that no longer uses it, then remove the index.
- **Never change the table's primary key** (`pk`, `sk`), its name or its billing setup in a way the diff shows as a replacement. CloudFormation would create a new, empty table, and RETAIN would leave the old one, with all the data, disconnected. Reject the approval if you see that.
- **Prefer index keys that existing items already have.** `byAuthor` uses `authorId` and `createdAt`, so DynamoDB filled it in for old recipes automatically. A brand-new attribute would need a backfill script first.

### Restoring the table

The table keeps **35 days of point-in-time recovery** and has **deletion protection**, both set in `infra/recipe_stack.py` and pinned by `infra/tests/test_recipe_stack_data.py`. Restore when the **data** is wrong or gone: a bad deploy wrote bad items, or something was deleted by mistake. If the site is broken but the data is fine, roll back the code instead.

**Know this before you need it** (from a practice restore on 2026-11-30):
- **A restore always makes a new table.** It can't write over the live one, and the API keeps reading the live one.
- **The newest moment you can restore to is about 5 minutes ago.** Anything written in those last minutes isn't in a restore.
- __TIMING__
- __NOT_COPIED__

**Steps:**
1. **Stop the damage first.** If a deploy is writing bad data, revert the commit, push and approve, so the restore isn't spoiled straight away.
2. **Pick the moment just before the damage**, in UTC. The deploy's time is in CodePipeline; the API access logs (`RecipeBook-ApiAccessLogs…`) show each request's route, status and time.
3. **Restore into a new table** (name it for the day):

   ```bash
   aws dynamodb restore-table-to-point-in-time --source-table-name RecipeBook-TableCD117FA1-F6S0IFRUF779 --target-table-name recipe-book-restore-20261130 --restore-date-time 2026-11-30T21:00:00Z --billing-mode-override PAY_PER_REQUEST --profile recipe-book --region us-east-2
   ```

4. **Wait until it's `ACTIVE`:** `aws dynamodb wait table-exists --table-name recipe-book-restore-20261130 --profile recipe-book --region us-east-2`. It gives up after about 8 minutes; run it again if so.
5. **Check it.** Count the items of each kind (`USER#`, `RECIPE#`, `FAMILY#`, `INVITE#`; ignore `RATE#`, which expire) in both tables, and look at the items you expect to get back.
6. **Copy back only what was damaged, into the live table.** Keep the API on the table CloudFormation manages. Pointing it at the restored table would mean editing the Lambda's `TABLE_NAME` by hand, the next deploy would undo that, and the restored table lacks the live one's settings. Copying back also keeps everything written since the restore point. Copy whole groups, for example everything under one `RECIPE#<id>` plus the `SHARE#` items, so feeds and families stay consistent. **There's no copy-back script yet:** write and test one before you need it.
7. **Delete the restored table** when you're done.

A restore is billed by the amount of data restored; for this table that rounds to $0.00.

## 5. Deploy from scratch (a new AWS account or Region)

1. Complete the setup in §1.
2. **Pipeline stack**: in `infra/cdk.json`, set `context.github` (owner, repo, branch), then run `npx cdk deploy RecipeBookPipeline --profile recipe-book`.
3. **Approve the GitHub connection** in the console: Developer Tools → Settings → Connections → `recipe-book-github` → *Update pending connection*. It stays **Pending** until a person does this; no API can.
4. **Push to `main`**, or start the pipeline from the console, then review and approve. The first deploy creates the whole app.
5. **Optional custom domain**: see §6. **Optional support email** (needs the domain): see §7.

## 6. Custom domain (how familyfoodiebook.com was set up)

1. **Register** the domain at an outside registrar. Route 53 Domains doesn't accept Free-plan accounts.
2. **Create a Route 53 hosted zone** for it, then set the zone's **four nameservers** at the registrar.
3. **Request the certificate in us-east-1** (CloudFront requires that Region; the project can't run CloudFormation there, so this is done with the CLI): `aws acm request-certificate --region us-east-1 --domain-name <domain> --subject-alternative-names www.<domain> --validation-method DNS`.
4. **Add the two validation CNAMEs** that ACM lists to the hosted zone, and **keep them forever** so the certificate renews automatically. Wait for the status **ISSUED**; usually minutes after DNS is live.
5. **Put the settings in `infra/cdk.json`** under `context.domain`: `name`, `certificateArn`, `hostedZoneId`. Commit, push, and approve the deploy.
6. CloudFront now serves both names. The CloudFront Function redirects `www.` and `*.cloudfront.net` to the main domain, and CORS allows only that domain.

## 7. Support email (support@familyfoodiebook.com)

The Privacy Policy and Terms send privacy, deletion, abuse and copyright requests to `support@familyfoodiebook.com`. Amazon SES receives that mail in us-east-2 and a small Lambda forwards it to the owner's inbox. Everything except the destination address is in `infra/recipe_stack.py` (`_support_mail`), turned on by `supportForwardToParameter` in `cdk.json` → `context.domain`.

**How a message travels:**
1. The sender's server looks up the domain's **MX** record and delivers to `inbound-smtp.us-east-2.amazonaws.com`.
2. SES checks the active receipt rule set (`MailRules`). Only two addresses have rules; mail for any other address is rejected.
   - `support@` → stored in the mail bucket under `support/`, then the **`MailForwarder`** Lambda runs.
   - `dmarc-reports@` → stored under `dmarc-reports/` only (daily DMARC reports from Google, Microsoft and others; not forwarded).
3. The forwarder skips anything SES marks as a virus or spam, or that fails the sender's own DMARC `reject` policy. Those stay in the bucket.
4. It sends a copy **from** `"<sender> via Family Foodie Book" <support@familyfoodiebook.com>` with **Reply-To** set to the original sender, to the address in Parameter Store `/recipe-book/support-forward-to`.
5. Pressing **Reply** in the inbox answers the sender directly, **from the inbox's own address** (not from support@). See "Replying as support@" below.

**DNS records** (all created by the stack; none of the existing records change):

| Name | Type | Value | Purpose |
|---|---|---|---|
| `familyfoodiebook.com` | MX | `10 inbound-smtp.us-east-2.amazonaws.com` | Mail for the domain goes to SES |
| `familyfoodiebook.com` | TXT | `v=spf1 include:amazonses.com ~all` | SPF for the bare domain |
| `_dmarc.familyfoodiebook.com` | TXT | `v=DMARC1; p=none; rua=mailto:dmarc-reports@familyfoodiebook.com` | DMARC, report-only for now |
| three `…._domainkey.familyfoodiebook.com` | CNAME | `….dkim.amazonses.com` | Easy DKIM, so mail SES sends for us passes DMARC |
| `mail.familyfoodiebook.com` | MX | `10 feedback-smtp.us-east-2.amazonses.com` | Custom MAIL FROM: bounces come back to SES |
| `mail.familyfoodiebook.com` | TXT | `v=spf1 include:amazonses.com ~all` | SPF for the MAIL FROM subdomain |

These are also step 1 of [plans/email-with-ses.md](plans/email-with-ses.md), so moving Cognito's emails to SES later needs no more DNS work.

**One-time setup outside the stack** (done 2026-10-26; repeat only for a new account or a new address). The address is personal, so it's kept out of Git and out of the CloudFormation template:
1. Store the destination: `aws ssm put-parameter --name /recipe-book/support-forward-to --type String --value <inbox address> --profile recipe-book`. In Git Bash, prefix the command with `MSYS_NO_PATHCONV=1` (see §9).
2. While SES is in the **sandbox**, it only sends to verified addresses, so verify the inbox: `aws sesv2 create-email-identity --email-identity <inbox address> --profile recipe-book`, then click the link AWS emails to it. Check with `aws sesv2 get-email-identity --email-identity <inbox address> --profile recipe-book` (`VerifiedForSendingStatus: true`). After SES production access is granted, this step isn't needed.
3. Deploy. The domain identity verifies itself within minutes of the DKIM records going live: `aws sesv2 get-email-identity --email-identity familyfoodiebook.com --profile recipe-book` shows `VerifiedForSendingStatus: true` and `DkimAttributes.Status: SUCCESS`.

**Changing the destination:** overwrite the parameter (`put-parameter … --overwrite`) and, while in the sandbox, verify the new address as in step 2. The forwarder reads the parameter for every message, so no deploy is needed.

**Testing:** from any other mailbox, send a message to `support@familyfoodiebook.com`. It should arrive within a minute, from "<you> via Family Foodie Book". If it doesn't:
- look in the inbox's spam folder;
- CloudWatch Logs → `RecipeBook-MailForwarderLogs…`: one JSON line per message, `"forwarded": true`, or `false` with a reason (`spam`, `virus`, `dmarc-reject`, `rejected`);
- the raw message is in the mail bucket (stack output `MailBucketName`) under `support/<message id>`.

**Look after the sending reputation:**
- **Don't press "Report spam"** on a forwarded message. The copy comes from familyfoodiebook.com, so the inbox provider learns that *our* domain sends spam (some providers also report it to SES as a complaint). That hurts delivery of the site's own emails later. Delete it, or make a filter.
- In the sandbox SES sends at most **200 messages a day**, 1 per second. That's plenty for support mail; production access (plan step 2) raises it.

**Replying as support@:** not set up yet. SES would need production access (the sandbox can only send to verified addresses), and then a way to send. One option is Gmail's "Send mail as" with SES SMTP credentials, which need an IAM user; check the project's policies allow that first. Until then, replies come from the inbox's own address.

**Reading stored mail and DMARC reports:** `aws s3 ls s3://<MailBucketName>/dmarc-reports/ --profile recipe-book`, then `aws s3 cp` a file. Each one is a whole email, with the report attached as a zipped XML file. Everything in the bucket is deleted automatically after 365 days.

**Cost:** SES receiving is $0.10 per 1,000 messages, plus $0.09 per 1,000 incoming 256 KB chunks; forwarding is $0.10 per 1,000 sent. At support volumes that's cents, paid from the Free plan credits.

**If the project is paused** (spend limit, or the Free plan ending), support@ stops receiving along with the site, and senders get a bounce.

### Deleting an account on request

There's no self-service "delete my account" yet, so a deletion request to support@ is done by hand within 30 days (the Privacy Policy's promise). The Privacy Policy says photos go with the account, so **photos are part of it**:
1. Find the person's `sub` (Cognito → the user pool → the user → `sub`).
2. **Recipes and their photos.** Either ask them to delete their recipes on the site first (deleting a recipe through the API removes its comments and its photos), or do it by hand: delete their `RECIPE#<id>` items and everything under each (comments, `SHARE` items) in DynamoDB, then step 3 removes the photos.
3. **Photos, by hand** (needed for anything step 2 didn't remove, including photos never saved on a recipe): in the media bucket, delete everything under `photos/<sub>/` and `checked/<sub>/` (`aws s3 rm s3://<MediaBucket>/photos/<sub>/ --recursive --profile recipe-book`, and the same for `checked/<sub>/`). The bucket is retained and has no versioning, so this is permanent.
4. In DynamoDB, delete the items with `pk = USER#<sub>`: the profile and every `PHOTO#…` item.
5. Delete the user in Cognito.

## 8. Monitoring and checking

| What | Where |
|---|---|
| API errors and timing | CloudWatch Logs → `RecipeBook-ApiFunctionLogs…` (one month of logs) |
| Every API request (route, status, latency, IP, auth error) | CloudWatch Logs → `RecipeBook-ApiAccessLogs…`, JSON lines |
| Pipeline runs and build logs | CodePipeline → `recipe-book`; CodeBuild → `recipe-book-test`, `-synth`, `-deploy` |
| Accounts | Cognito → user pool `us-east-2_aMAe1QAlk` |
| Data | DynamoDB → the `RecipeBook-Table…` table (Explore items) |
| support@ forwarding (one line per message, no content) | CloudWatch Logs → `RecipeBook-MailForwarderLogs…` |
| Received mail and DMARC reports | S3 → the bucket in the `MailBucketName` stack output (`support/`, `dmarc-reports/`) |
| SES identities, sandbox status, receipt rules | SES console (us-east-2) → Identities; Account dashboard; Email receiving |
| Weekly metrics email (one line per run: the subject, totals only) | CloudWatch Logs → `RecipeBook-WeeklyReportLogs…` |
| Photo check failures | CloudWatch → Alarms → `…PhotoCheckErrors…` (us-east-2; no notification, look here); details in `RecipeBook-PhotoCheckLogs…` |
| Spend and credits | AWS Settings → Billing |

Quick live checks: `https://familyfoodiebook.com/` returns 200; `/favicon.ico`, `/manifest.json` and `/sw.js` return 200; the API's `/public/recipes` returns 200; `/me` with no token returns 401.

### Weekly metrics email

Every **Monday at 8:00 a.m. Central** (EventBridge Scheduler, time zone `America/Chicago`, so daylight saving time doesn't move it), the `WeeklyReport` Lambda (`backend/metrics_report/report.py`) emails the owner the last 7 days, compared with the 7 days before:

| Line | Counted from |
|---|---|
| **Visitors** (and requests to the API) | Distinct IP addresses in the API access logs, using one Logs Insights query per week. Nearly every page load calls the API, and crawlers that don't run JavaScript don't. A shared network counts once, and a phone that changes networks can count twice, so treat it as an estimate. |
| **New accounts** (and how many aren't confirmed yet) | Cognito users by creation date, listed **without their attributes**, so no email addresses are read. |
| **New recipes** (split into public, family and draft), **new families**, **new comments** | `createdAt` in the table, read with a scan of four fields. A draft that's shared later counts as new again on the day it's shared. Deleted items aren't counted. |

Totals (all-time) are shown for accounts, recipes, families and comments. The email comes from `reports@familyfoodiebook.com` (Reply-To is support@) and goes to the address in Parameter Store `/recipe-book/report-to`. The Privacy Policy says the site counts totals from its own logs and never identifies anyone. Keep it that way: the report must only ever send counts.

- **Send one now:** `aws lambda invoke --function-name <WeeklyReportFunction output> --profile recipe-book out.json`. It answers with the subject line.
- **Change the inbox:** overwrite the parameter (`aws ssm put-parameter --name /recipe-book/report-to --type String --value <address> --overwrite --profile recipe-book`; in Git Bash, prefix it with `MSYS_NO_PATHCONV=1`). While SES is in the sandbox, verify the new address first (§7, step 2).
- **Change the day or time:** `WeeklyReportSchedule` in `_weekly_report()` (`infra/recipe_stack.py`).
- **Turn it off:** remove `weeklyReportToParameter` from `cdk.json` → `context.domain`, then deploy.
- **If no email arrives:** check the spam folder, then `RecipeBook-WeeklyReportLogs…`. The scheduler retries a failed run twice. A run fails without sending if the Logs Insights query fails or takes over a minute.
- **Cost:** Logs Insights charges per GB scanned, and a week of access logs is far below 1 GB, so each run costs a fraction of a cent. The scan, Lambda and one email a week are within free allowances.

## 9. Troubleshooting (problems actually met on this project)

| Symptom | Cause | Fix |
|---|---|---|
| `EPERM` errors from `cdk synth` locally | OneDrive locks files in `infra\cdk.out` while syncing | Synthesize to a folder outside OneDrive: `npx cdk synth --output <a temp folder>` |
| `git commit -m "…"` cuts the message at quotes in PowerShell 5.1 | PowerShell passes quoted text to Git incorrectly | Write the message to a file and use `git commit -F <file>` |
| An AWS command in Git Bash says a log group "doesn't exist" | Git Bash rewrites `/aws/...` into a Windows path | Run it with `MSYS_NO_PATHCONV=1`, or use PowerShell |
| `ExpiredToken` / "credentials expired" / "Your session has expired" | The `aws login` session ended | Run `aws login --profile recipe-book` again. If it then says "The pending authorization … has expired", the browser step took too long; run it again, and it finishes at once while you're still signed in to AWS in the browser. |
| The Test stage fails after the tests pass, naming a package and a `GHSA-…`/`PYSEC-…` ID, or printing a bandit issue | A security scan found something | See §3, *Security scans* |
| A page errors right after a deploy; the Lambda log says "Cannot read from backfilling global secondary index" | A new index is still being built (CloudFormation finishes before DynamoDB does) | Wait for the index to show `ACTIVE` (see §4, *Changing the database*). Next time, deploy the index before the code that uses it. |
| `aws cloudformation describe-stack-resources` doesn't list a resource you know exists | That command returns at most 100 resources, and this stack has more | Use `aws cloudformation list-stack-resources`, which pages through all of them |
| Push to GitHub asks for credentials or fails | A stale stored credential | Push from a terminal; Git Credential Manager opens a browser sign-in |
| Local server won't start: port in use | An old server process is still running | Stop it, or set `$env:PORT` to another port |
| A public recipe with ordinary cooking words is refused ("…contains violence") | That guardrail filter is too strict for the wording | Lower its strength in `GUARDRAIL_FILTERS` after trying it (§4, *Content rules*) |
| Saving says "We couldn't check this just now" | The guardrail call failed or was throttled (`Content check unavailable` in the API log) | Wait and retry. If it keeps happening, check the Bedrock service quotas for `ApplyGuardrail` text units in us-east-2 |
| A recipe appears twice | Before 2026-11-27, a slow Publish could be tapped again | Now prevented; delete the extra copy from its page (its author) or, for someone else's, by its key in DynamoDB after checking nothing is under it |
| A photo stays on "Checking…" (the `PhotoCheckErrors` alarm is usually *In alarm*) | The PhotoCheck Lambda hasn't run, or failed: Lambda retries twice over a few minutes, then gives up, and the photo stays pending (it fails closed, so no one but its author sees it) | Read the `PhotoCheck` log group. If the cause has passed (Rekognition throttled or down), run the check again: Lambda console → `PhotoCheck` → *Test* with the event `{"Records":[{"s3":{"object":{"key":"photos/<userId>/<photoId>/full"}}}]}` (from the `PHOTO` item). If the upload is gone, the author removes the photo and adds it again. A photo **not yet on a recipe** expires on its own after 2 days; one **already saved on a recipe** stays pending until re-checked or removed from the recipe. |
| Console shows `403 /something` on the live site | The file doesn't exist (private S3 answers 403 for missing files) | Add the file to `frontend/`; `test_frontend.py` checks linked files exist |
| An installed app still shows the old version after a deploy | It was opened without a connection, so it used its saved copies | Close it fully and reopen it while online. In desktop Chrome, DevTools → *Application* → *Service workers* → *Update* (or *Unregister*) |
| The service worker didn't install (DevTools → *Application* shows an error) | A file in `SHELL` couldn't be downloaded, so the whole install was abandoned | Check every `SHELL` entry exists; `test_frontend.py` checks this for everything except `config.json`, which the deploy writes |
| New pipeline run never starts | An earlier run is waiting for approval (QUEUED mode) | Approve, reject or stop the earlier run |
| Sign-up emails stop arriving | Cognito's built-in sender allows only about 50 emails a day | Switch Cognito to Amazon SES; see [plans/email-with-ses.md](plans/email-with-ses.md) |
| Sudden "Access Denied" on things that worked | The project's spend limit, or the Free plan's credits or end date | AWS Settings → Billing; check the plan and spend limit |
| `aws login` says "Invalid choice", or other commands say "Unable to locate credentials" | Two AWS CLIs are installed. The one first on the PATH (`C:\Program Files\Amazon\AWSCLIV2`, v2.22) predates `aws login` and can't read its sign-in | Use `C:\Users\jacob\AppData\Local\Programs\Amazon\AWSCLIV2\aws.exe` (v2.38), or uninstall the old one |
| Mail to support@ isn't forwarded; the log says `"reason": "rejected"` and "not verified" | SES is in the sandbox and the inbox address isn't verified | Verify it (§7, step 2) and click the emailed link |
| Mail to support@ bounces | The receipt rule set isn't active, or the domain identity isn't verified yet | SES console → Email receiving: `MailRules…` should be **Active**; Identities: `familyfoodiebook.com` **Verified** |

## 10. Cleanup

- **Remove the app**: `cd infra; npx cdk destroy RecipeBook --profile recipe-book`. The **DynamoDB table, Cognito user pool, mail bucket and photo (media) bucket are kept** (RETAIN). Delete them by hand only if you really want the data, accounts and support mail gone. Destroying also deactivates the receipt rule set, so support@ starts bouncing.
- **Made by hand for support email** (§7) and the weekly metrics email (§8), not removed by `cdk destroy`: the Parameter Store parameters `/recipe-book/support-forward-to` and `/recipe-book/report-to`, and the SES identity for the inbox address.
- **Remove the pipeline**: `npx cdk destroy RecipeBookPipeline`.
- **Keep** the hosted zone, the certificate (and its validation records) and the CDK bootstrap stack (`CDKToolkit`) if you plan to redeploy.
- **Known leftovers** from an earlier teardown, both empty and safe to delete once you confirm: table `RecipeBook-TableCD117FA1-T61QGMDHM8PS` and user pool `us-east-2_bRqGjSz7A`.
