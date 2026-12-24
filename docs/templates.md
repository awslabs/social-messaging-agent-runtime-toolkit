# Templates

- [Defining Templates](#defining-templates)
- [Syncing Templates](#syncing-templates)
  - [Validating locally](#validating-locally)
- [Sending Templates](#sending-templates)
- [Template Prefix](#template-prefix)

WhatsApp requires pre-approved message templates for outbound messages to users who haven't messaged you in the last 24 hours. SMART (Social Messaging Agent Runtime Toolkit) provides a YAML-based template registry and a sync command to register templates with Meta via EUM Social.

Templates are also how a business starts a conversation, and whether Meta lets your business start one — and what you must be able to prove about the user's permission — depends on the user's country. See [Regional requirements for Brazil, Indonesia, and the EU](getting-started.md#regional-requirements-for-brazil-indonesia-and-the-eu) before you rely on template messages reaching users there.

## Defining Templates

Edit `templates.yaml` in your project:

```yaml
templates:
  - name: appointment_confirmed
    category: UTILITY
    language: es_MX
    components:
      - type: BODY
        text: "✅ Tu cita para ver el {{1}} ha sido confirmada para el {{2}} a las {{3}}."
        variables:
          - position: 1
            name: car
          - position: 2
            name: date
            format: date
          - position: 3
            name: time
            format: time

  - name: payment_receipt
    category: UTILITY
    language: es_MX
    components:
      - type: BODY
        text: "Tu pago de {{1}} fue procesado exitosamente."
        variables:
          - position: 1
            name: amount
            format: currency
```

### Variable Formats

| Format | Example input | Rendered output |
|--------|--------------|-----------------|
| `date` | `"2026-02-10"` | `"10 de febrero de 2026"` |
| `time` | `"09:00"` | `"09:00"` |
| `currency` | `"500"` | `"$500.00"` |
| *(none)* | `"Downtown Loft"` | `"Downtown Loft"` |

## Syncing Templates

`socialagent templates sync` registers the templates in the project's templates file with Meta via EUM Social. It runs in two places: automatically, in CodeBuild, during a deploy (`infra-terraform/modules/templates`), and by hand when you want to push template changes without a full deploy. It exits non-zero if any template is rejected, so a rejection fails the deploy.

A deploy runs the sync only when the stack has both a templates file (`whatsapp.templates`) and a phone number (`whatsapp.phone_number_id`), and then on the first such deploy and on each one that changes something the sync reads: the templates file, the SDK the build installs, the phone number, the template prefix, the sync role's policy (which `whatsapp.phone_number_id` and `whatsapp.waba_id` set), or the CodeBuild project (a new Region replaces it). The sync also waits for the agent runtime, and the runtime for the stack's IAM roles and its AgentCore Memory, so a deploy that changes any of those, such as one that changes the agent's code or its configuration, runs it too. A deploy that changes none of these runs no sync, so a template missing for any other reason, such as one deleted from the WhatsApp Business Account, comes back on the next deploy that runs the sync, or when you run it by hand. A sync that fails runs again on the next deploy, whether or not that deploy changes anything.

Inside a project, everything it needs comes from `socialagent.<env>.yaml`:

```bash
uv run socialagent templates sync            # uses socialagent.dev.yaml
uv run socialagent templates sync --env prod
```

Each value is taken from the first source that has it: the flag, then `socialagent.<env>.yaml`, then an environment variable, then the default. Outside a project (in CI, for example) pass flags or set the environment variables.

| Flag | From `socialagent.<env>.yaml` | Env var | Default |
|------|-------------------------------|---------|---------|
| `--env` | — | — | `dev` |
| `--phone-number-id` | `whatsapp.phone_number_id` | `PHONE_NUMBER_ID` | none (required) |
| `--templates` | `whatsapp.templates` | `TEMPLATES_PATH` | `templates.yaml` in the project |
| `--prefix` | `whatsapp.template_prefix`, else `<environment>_<project>_` with hyphens as underscores | `TEMPLATE_PREFIX` | empty |
| `--region` | `region` | `AWS_REGION` | `us-east-1` |

The derived prefix is the one Terraform gives the deployed stack, so a manual sync registers the names the Lambdas look up.

Output:
```
Using socialagent.dev.yaml: prefix 'dev_mybot_', region us-east-1
Created: 2  Updated: 0  Deleted: 0  Skipped: 0  Failed: 0
  + dev_mybot_appointment_confirmed
  + dev_mybot_payment_receipt
```

Options:
- `--force` — re-register templates that already exist (see below)
- `--delete-removed` — delete templates registered with Meta under this prefix that are no longer in the YAML; refused when the prefix is empty. It lists what it would delete and asks first (`--yes` skips the question; without a terminal it is required). Names are matched by prefix, so another project whose prefix starts with this one (`dev_bot_` matches `dev_bot_v2_*`) is included: check the list
- `--skip-validation` — sync even when local validation finds errors (see [Validating locally](#validating-locally))

### The template sync role

The sync that runs in CodeBuild during a deploy uses the stack's template sync role, which allows three calls: `GetLinkedWhatsAppBusinessAccountPhoneNumber` on the stack's number, to find its WhatsApp Business Account (WABA), and `ListWhatsAppMessageTemplates` and `CreateWhatsAppMessageTemplate` on that WABA. Set `whatsapp.waba_id` in `socialagent.<env>.yaml` to the number's WABA (its ARN or its `waba-<id>` id) to grant the two template calls on that WABA only; unset, they apply to every WABA of the account in the stack's Region. Read the id in the EUM Social console, or from `linkedWhatsAppBusinessAccountId` in:

```bash
aws socialmessaging get-linked-whatsapp-business-account-phone-number --id <phone id>
```

When a deploy syncs templates (`whatsapp.templates` and `whatsapp.phone_number_id` both set), a change to `whatsapp.waba_id`, or to any other grant of the role, runs the sync again under the new policy, so a `waba_id` that is not the number's WABA fails that deploy with `AccessDenied`. The same value limits the webhook, notification and event roles' template listing, which checks each template before it is sent (see [Sending Templates](#sending-templates)). After moving the stack to a number on another WABA, update `whatsapp.waba_id` too, or clear it; a bind in the admin console names the new value in its `projectConfig`.

The role grants no update, get or delete. `--delete-removed`, and any other run by hand, uses the credentials of whoever runs it, not this role.

### How sync reconciles templates

Sync compares the names in your YAML against the templates already registered with Meta:

- **New** templates (in YAML, not registered) are created.
- **Already-registered** templates are **skipped** by default and reported under `Skipped`.
- **Removed** templates (registered, not in YAML) are deleted only with `--delete-removed`.

Sync does **not** diff template bodies. The provider listing API
(`list_whatsapp_message_templates`) returns only metadata — name, status,
language, category — never the body text, so a body-level diff is not possible
from the listing. Re-registering unchanged templates would also re-trigger
Meta's review, which can reclassify a UTILITY template as MARKETING.

To push a changed body, edit the YAML and run with `--force`, which
re-registers every local template regardless of current state (reported under
`Updated`):

```bash
uv run socialagent templates sync --force
```

### Body constraints Meta enforces

A body that reads fine locally can still be rejected at registration:

- **A variable cannot open or close the body.** Put static text at both ends.
- **Variable count is judged against body length.** Too many placeholders for too little surrounding text fails with `InvalidParametersException: This template has too many variables for its length.` The threshold is not a fixed variable count and is not published; bodies with six variables and ~216 characters of static text register fine. Give each variable surrounding text.
- **Emojis, branding or promotional phrasing** get the template reclassified as MARKETING, which changes the sending rules. Keep it plainly transactional.

`templates sync` exits non-zero when any template is rejected, so a bad body fails the deploy that triggers the sync.

### Validating locally

`socialagent templates validate [--env] [--templates] [--prefix]` checks `templates.yaml` for the causes above without calling AWS. A project with no templates file and no templates path configured (`--templates`, `TEMPLATES_PATH` or `whatsapp.templates`), such as one from the `minimal` blueprint, has nothing to check: the command says so and exits 0. A configured path that does not exist, a `templates.yaml` that is a directory or a broken symlink, and a run outside any project are still errors. `templates sync` runs the same checks on the templates it is about to send (new ones, plus every one with `--force`) and registers nothing while any of them has an **error** (`--skip-validation` overrides, for a rule you know Meta has relaxed). A template that is already registered is skipped rather than sent, so it is not checked again: one Meta has already approved never blocks a sync, including the one CodeBuild runs during a deploy. A new malformed body there fails in seconds with the rule named.

| Severity | Check |
|---|---|
| error | body opens or closes on a variable |
| error | name already carries the prefix (sync would register `dev_bot_dev_bot_x`), or is not lowercase letters, digits and underscores |
| error | placeholders not `{{1}}..{{n}}` in order; `variables` or `example.body_text` not matching them |
| error | missing or unknown `category`, missing `language`, no or several BODY components, body over 1024 characters, duplicate names |
| warning | fewer than 25 static characters per variable (a heuristic: Meta's real threshold is unknown) |
| warning | emoji, or the stack's `brand.name`, in a UTILITY template (reclassification risk) |

Warnings never block: the density threshold is a heuristic with an unknown true value, and reclassification happens after registration. Passing validation is therefore not a promise of UTILITY approval.

> **Registration is not approval.** Every template the blueprints ship registers cleanly. Meta's approval review runs afterwards and asynchronously: `templateStatus` starts as `PENDING`, and a template that registered cleanly can still come back reclassified as MARKETING, which changes the sending rules. Read the current state with `aws socialmessaging list-whatsapp-message-templates --id <waba-id>` rather than assuming a successful sync means an approved template.

## Sending Templates

Every template send checks the template first. EUM Social accepts a send of a template Meta has not approved, and WhatsApp drops it later, reported only as a failed delivery status, so the provider lists the WhatsApp Business Account's templates and raises `TemplateNotApprovedError` (`socialagent.providers`), sending nothing and logging a WARNING that names the template, unless the template is `APPROVED` in the language asked for. A Lambda-side handler that catches the error from `ctx.send_template` can fall back: the `personal-assistant` reminder and scheduled task result fall back to text, which WhatsApp delivers only inside the user's 24-hour window. An agent-side `notify.send_template` never sees the error: the webhook logs a refused queued template and sends the rest of the turn, and the notification Lambda answers a refused immediate one with a handled 400 that names the template, language and status, so Lambda runs the event once instead of three times, each counting in `Errors`, and puts nothing in the DLQ; the provider's WARNING is its trace (a recorded schedule also logs the scheduler's "failed permanently" ERROR, which a refusal is), and the admin console reports it as not sent. A template found approved is not looked up again for 5 minutes. One found not approved is refused without a lookup for 60 seconds, so its approval takes effect within 60 seconds. Both answers are kept per Lambda execution environment (each builds its own provider), not across them: sends of a `PENDING` template that reach the same warm environment list the templates once, but a burst such as a reminder firing for many users runs as concurrent invocations, and its first send in each new environment looks the template up. When the lookup itself fails (a role without the grant, a throttle; it gets two attempts of a few seconds), the template is sent unchecked and a WARNING says so, unless the same environment refused it within those 60 seconds. So a throttle does not let the template out of an environment that already found it `PENDING`, while a throttled first lookup in a new environment still sends it unchecked. The webhook, notification and event roles may look up the WABA of the stack's number only, and list templates only on the WABA in `whatsapp.waba_id` (every WABA of the account in the stack's Region when it is unset), so with a `waba_id` that is not the number's WABA every lookup fails and every template is sent unchecked, with that WARNING. The webhook logs a failed delivery status as a WARNING (the first, when one notification carries several) (`WhatsApp did not deliver a message to …`), with the number masked and Meta's error title: that line is the only trace of a send WhatsApp accepted and then dropped, such as a text outside the 24-hour window.

### From the Notification Handler

The notification Lambda accepts `send_template` operations:

```python
# Invoked by socialagent_runtime.notify or EventContext
{
    "source": "socialagent",
    "operation": "send_template",
    "data": {
        "phone": "+5215500000000",
        "template_name": "appointment_confirmed",
        "params": ["Downtown Loft", "2026-02-10", "09:00"]
    }
}
```

### From an Event Handler

```python
@app.on_event("appointment_booked")
async def handle_booking(event: dict, ctx: EventContext):
    await ctx.send_template(
        event["phone"],
        "appointment_confirmed",
        params=[event["property"], event["date"], event["time"]],
    )
```

### From the Agent

```python
from socialagent_runtime import notify

await notify.send_template(
    phone,
    "appointment_confirmed",
    params=["Downtown Loft", "2026-02-10", "09:00"],
)
```

## Template Prefix

The `template_prefix` in `SocialAgentConfig` is applied automatically when sending templates via the notification handler. You don't need to include the prefix in your code — just use the base name:

```python
config = SocialAgentConfig(
    ...,
    template_prefix="prod_mybot_",  # applied automatically
)

# In your code, just use the base name:
await ctx.send_template(phone, "appointment_confirmed", params=[...])
# Sends: prod_mybot_appointment_confirmed
```
