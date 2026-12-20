# Wirefly — Email

Mail in a flow. **Email send** sends a mail through any SMTP server: a daily report, an alert with a
photo attached. **Email in** watches an IMAP mailbox and sends one message per new mail: a command by mail, an
invoice to file, a reply to wait for. They use Python's own mail libraries, so the pack installs nothing.

## Install

In Wirefly: **Manage palette** › **Install**, then pick **Email** in the catalogue, or choose *From git* and give
`https://github.com/wirefly-dev/wirefly-email`. The nodes appear in the palette's **Network** category.

## Nodes

![A daily report sent by mail, and commands read from the inbox](docs/nodes/email.png)

### Email send

**Server**, **Port** and **Security** (`starttls` on 587 by default, `ssl` on 465, `none` for a local relay) say
where to send; **User** and **Password** sign in. The password defaults to `${EMAIL_PASSWORD}`: keep it in an
**Env** node (secret row). Gmail and Outlook want an *app password*, not the account's own. **From**, **To** and
**Subject** are the defaults.

`msg.payload` is the text. `msg.to`, `msg.cc` and `msg.bcc` (a text such as `"a@x.fr, Bob <b@y.fr>"`, or a
list) replace **To**; `msg.subject` (or `msg.topic`) the subject. `msg.html` adds an HTML version, and
`msg.attachments` = `[{"filename": "photo.jpg", "content": <bytes>}]` attaches files: a camera snapshot, a CSV
from a File in node.

Once the server took the mail, the message goes on with `msg.email` = `{"to", "message_id"}`. A refused
login, an unknown recipient or a server out of reach is the node's error, for a Catch node.

### Email in

**Server** and **Port** (`imap.gmail.com`, 993 over SSL by default), **User**, **Password**, **Folder** (`INBOX`)
and **Check every** (60 s) say where to look. Each new mail becomes a message: `payload` the text, `topic` the
subject, `from` the sender's address (`from_name` the name), `to`, `date`, `message_id`, `html`, and
`attachments` = `[{"filename", "content_type", "size", "content"}]`.

A new mail is an unread one: the node marks what it sent on as read, so each mail comes once. **From** keeps only
the mails of some senders (the others stay unread): put your own address there before acting on commands. A
failed check turns the status red; the next one tries again.

## Example flows

`examples/email.yaml` mails a report every evening at 20:00, and turns mails from yourself with the subject
"lights off" into a command. Set the servers, the addresses and `EMAIL_PASSWORD` first.

```bash
cp examples/email.yaml <project>/flows/
```

## Test flows

`examples/tests` needs no mail account: a Function of the same Wirefly runs a small SMTP and IMAP server
(`tests/fake_mail.py`, on 127.0.0.1 ports 39251 and 39252). Four checks: a mail sent comes back through IMAP, a
refused recipient, a wrong password, no recipient. **All tests** turns green on the **Tests** page in about ten
seconds (Email in checks every 5 s there).

```bash
cp -r examples/tests/{flows,dashboard.yaml,wirefly.yaml} <project>/   # an empty project: they replace its flows
```

## Development

```bash
uv sync
uv run wirefly pack check
uv run ruff check . && uv run ruff format --check .
uv run pytest
uv run python scripts/build_test_flows.py   # writes examples/tests again (also after a change of tests/fake_mail.py)
```

The CI (`.github/workflows/ci.yml`) runs ruff, `wirefly pack check --head` and the tests against the newest
Wirefly release, on every push and every Monday.
