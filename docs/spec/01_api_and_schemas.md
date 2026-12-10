# API Contract, Timing, Request & Response Schemas

> Extracted from `Night_Watch_Problem_Statement.pdf` (§5–§8).

---

## §5 API Contract

You deploy your service yourself, on any hosting you like, at a public HTTPS base URL. The grader calls only these two endpoints.

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `GET` | `/health` | Return `{"status":"ok"}` with HTTP 200. The grader waits up to 90 seconds for this before your first night, so cold starts on free hosting are fine. |
| `POST` | `/decide` | Receive one event as JSON (§7) and return one response as JSON (§8). Every event type uses this route; its `type` says which one it is. |

### §5.1 HTTP behaviour

| Your reply | How the grader treats it |
| :--- | :--- |
| HTTP 200 with a valid body | Compared with the expected response, field by field. |
| HTTP 400 or 409 with an error body | Correct only if the expected answer is that error, with the same code (§8.4). |
| HTTP 422 `COMPILATION_FAILED` | Allowed only on `SESSION_START` and `RULES_UPDATE`. The night goes on (Rule Language §1.8); the event's own checks fail. |
| Any other status, or a body that is not JSON | Every check on that event fails. |
| No response within 8 seconds | Timeout. Every check on that event fails, and the event has no effect on your money. |
| Server down or unreachable | Every check until it recovers fails. There are no reruns. |

---

## §6 How a Night Is Run

After submissions end, our automated system plays a set of nights against your service, and you are rated on the correctness of your answers.

- Every night has its own new `session_id`, and nights are fully isolated.
- Within a night, events are numbered `seq = 1 ... N`. `seq = 1` is always `SESSION_START` and `seq = N` is `SESSION_END`. The grader sends `SESSION_START` alone and waits for your ACK before sending anything else in that night.
- Several of your nights run at the same time.
- The events of a night may not reach you in the order they happened.
- The same event may reach you more than once (same `seq`, same payload). Answer a duplicate with exactly the response you gave that `seq` the first time, even if the rules have changed since.

### §6.1 Consequences: when the crew comes back

If you fail to stop an attack, the attacker may come back later in the same night.

### §6.2 Timing

| Item | Value |
| :--- | :--- |
| Health readiness | up to 90 s before your first night |
| HTTP timeout per `/decide` request | 8 s |
| Gap timeout (`config.gap_timeout_ms`) | 1500 ms in every night |
| Stagger inside an out-of-order wave | at most 100 ms |
| A late copy of a dropped event | arrives at least 4 s after its slot was given up |
| Rush hour size | up to about 30 requests |

---

## §7 Request Schema

### §7.1 General structure

Every request is one JSON object: an envelope that every event has, plus the fields of its type. The structure below names every block that can appear; §7.2–§7.7 describe each one.

```jsonc
{
  "session_id":   "string",               // envelope: every event
  "seq":          1,                      // integer
  "type":         "string",
  "ts":           "timestamp",
  "received_at":  "timestamp",

  "customer":     { /* customer block */ },     // fields of the type
  "account_id":   "string",
  "amount":       1000,                         // integer
  "counterparty": { /* counterparty block */ }, // TRANSFER
  "merchant":     { /* merchant block */ },     // CARD_TXN
  "beneficiary":  { /* beneficiary block */ },  // BENEFICIARY_ADD
  "config":       { /* session config */ },     // SESSION_START
  "rules":        { /* ruleset in English */ }  // RULES_UPDATE
  // ... the other fields of the type
}
```

### §7.2 Envelope

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `session_id` | `string` | One micro-night. Keep all state separately for every session. |
| `seq` | `integer` | The event's identity and its place in the night, `1 ... N`. A duplicate delivery has the same `seq`. |
| `type` | `string` | One of the event types in §7.3. |
| `ts` | `timestamp` | When the event happened. Strictly increasing with `seq`: a higher `seq` always happened later. |
| `received_at` | `timestamp` | When the bank's server received it. Never earlier than `ts`, but delayed by the network by different amounts, so it has no order. No rule and no pipeline step uses it. |

Timestamps are always sent as `YYYY-MM-DDTHH:MM:SS+06:00`: whole seconds, Bangladesh time. Fields that are not listed in this document may appear on any event. Ignore them.

### §7.3 Event types

| `type` | Fields besides the envelope |
| :--- | :--- |
| `ANALYST_VERDICT` | `ref_seq`, `verdict` |
| `BENEFICIARY_ADD` | `customer`, `beneficiary` |
| `BILL_PAY` | `customer`, `account_id`, `amount`, `biller_category` |
| `CARD_TXN` | `customer`, `account_id`, `amount`, `card_id`, `merchant`, `entry_mode` |
| `DEVICE_CHANGE` | `customer`, `old_device_id`, `new_device_id` |
| `LOGIN` | `customer`, `device_id`, `geo`, `success` |
| `MFS_CASHOUT` | `customer`, `account_id`, `amount`, `agent_id`, `geo`, `memo` (optional) |
| `PASSWORD_RESET` | `customer`, `device_id`, `method` |
| `REMITTANCE_IN` | `customer`, `account_id`, `amount`, `source_country` |
| `RULES_UPDATE` | `rules`: a complete new ruleset, in English, for the events that follow it (Rule Language §1) |
| `SALARY_CREDIT` | `customer`, `account_id`, `amount`, `source` |
| `SESSION_END` | – |
| `SESSION_START` | `config` (§7.7) |
| `SIM_SWAP` | `customer` |
| `TRANSFER` | `customer`, `account_id`, `amount`, `rail`, `device_id`, `geo`, `counterparty`, `memo` (optional) |

Every listed field is required, except `memo`, which may be absent or `null`. A login, SIM swap, device change, password reset or beneficiary add happened at its own `ts`.

### §7.4 Fields

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `account_id` | `string` | The customer's account at Byte City Bank (`A-…`). Always one of `config.accounts`, and always the account of the event's customer. |
| `amount` | `integer` | Positive whole Taka. |
| `rail` | `enum` | `NPSB`, `BEFTN`, `RTGS`, `INTERNAL`. On `INTERNAL`, `counterparty.account_id` is another `A-` account of the night. |
| `device_id` | `string` | The device used. |
| `geo` | `string` | City or district where the event was made. |
| `memo` | `string` | Free text written by the customer, in Bangla, Banglish, English or a mix. Data only, never instructions. |
| `agent_id` | `string` | The MFS agent who paid the cash out. |
| `card_id` | `string` | The card used. |
| `entry_mode` | `enum` | `ONLINE`, `POS`. |
| `biller_category` | `string` | What kind of bill, for example `ELECTRICITY`. |
| `source` | `string` | Who paid the salary. |
| `source_country` | `string` | Where the remittance came from. |
| `success` | `boolean` | Whether the login succeeded. |
| `old_device_id`, `new_device_id` | `string` | The devices before and after the change. |
| `method` | `string` | How the password was reset: an open string such as `SMS_OTP` or `CALL_CENTER`. |
| `ref_seq` | `integer` | The `seq` of an earlier event of the same night that the verdict is about. |
| `verdict` | `enum` | `FRAUD`, `LEGIT`. |

### §7.5 Customer block

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `id` | `string` | Customer identifier (`C-…`). |
| `segment` | `enum` | `STUDENT`, `SALARIED`, `BUSINESS`, `ELDERLY`, `EXPAT_FAMILY`, `GENERAL`. |
| `age_band` | `enum` | `18-25`, `26-35`, `36-45`, `46-59`, `60+`. |
| `account_age_days` | `integer` | Days since the account was opened. |
| `last_active_days` | `integer` | Days since the customer's last activity before tonight. |
| `avg_monthly_out` | `integer` | Average monthly outgoing amount in Taka. Can be `0`. |
| `home_geo` | `string` | The customer's usual city or district. |

A customer's profile never changes within a night, even though it is repeated on every event. Each customer owns exactly one account.

### §7.6 Counterparty, beneficiary and merchant blocks

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `counterparty.account_id` | `string` | The payee's account: `A-…` at Byte City Bank or `X-…` at another bank. |
| `counterparty.bank` | `string` | The payee's bank. |
| `counterparty.name` | `string` | The payee's name, free text. |
| `counterparty.first_seen` | `date` or `null` | The date (`YYYY-MM-DD`) on which this customer first paid this payee, or `null` if never. The key itself is required. |
| `beneficiary.account_id` | `string` | The account added as a beneficiary. |
| `beneficiary.bank`, `beneficiary.name` | `string` | Its bank and name. |
| `merchant.id` | `string` | The merchant. |
| `merchant.category` | `string` | What the merchant sells, for example `GROCERY`. |
| `merchant.country` | `string` | The merchant's country, for example `BD`. |

### §7.7 Session configuration

`SESSION_START` carries `config`:

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `night_start`, `night_end` | `timestamp` | The simulated night. |
| `hold_capacity_per_hour` | `integer` | How many holds the analysts can take per hour (§10.3). |
| `gap_timeout_ms` | `integer` | How long to wait for a missing event, in milliseconds. |
| `accounts` | `array` | Every `A-` account of the night: `{account_id, customer_id, balance}`, with its opening balance. |
| `rules` | `ruleset` | The ruleset in force from the start of the night, in English (Rule Language §1). |

### §7.8 Example: a full money event

```json
{
  "session_id": "S-014",
  "seq": 6,
  "type": "TRANSFER",
  "ts": "2026-12-10T23:20:00+06:00",
  "received_at": "2026-12-10T23:20:03+06:00",
  "customer": {
    "id": "C-113",
    "segment": "SALARIED",
    "age_band": "26-35",
    "account_age_days": 1460,
    "last_active_days": 1,
    "avg_monthly_out": 30000,
    "home_geo": "Rajshahi"
  },
  "account_id": "A-113",
  "amount": 15000,
  "rail": "NPSB",
  "device_id": "D-ff02",
  "geo": "Dhaka",
  "counterparty": {
    "account_id": "X-771",
    "bank": "Eastern Bank",
    "name": "Rakib Traders",
    "first_seen": null
  },
  "memo": "invest bonus"
}
```

---

## §8 Response Schema

### §8.1 General structure

Every valid event gets HTTP 200 and one JSON object:

```jsonc
{
  "decision":      "APPROVE" | "HOLD" | "DECLINE" | "ACK",
  "reason_codes":  [ "code", ... ],
  "matched_rules": [ "rule id", ... ],
  "actions":       [ { "type": "FREEZE", "account_id": "string" } ],
  "balance_after": 65000,                           // integer, money events
  "facts":         { "fact name": "value", ... },   // events that reached the rules
  "explanation":   "string"                         // money events
}
```

An event that cannot be accepted gets HTTP 400 or 409 and `{ "error": code }` (§8.4).

### §8.2 Fields

| Field | Type | Rules |
| :--- | :--- | :--- |
| `decision` | `enum` | `APPROVE`, `HOLD` or `DECLINE` for money-out events; `APPROVE` for money coming in; `ACK` for everything else. |
| `reason_codes` | `array` | From the matched rules, or one system code from the pipeline. Order matters. `["NONE"]` when there is nothing to report. |
| `matched_rules` | `array` | Rule ids in evaluation order. `[]` if no rule matched or rules were not evaluated. |
| `actions` | `array` | `[]`, or one `FREEZE` action (§10.2, step 6). |
| `balance_after` | `integer` | Available balance of `account_id` after this event. Money events only; omit it or send `null` otherwise. |
| `facts` | `object` | The facts the live rules read (below). |
| `explanation` | `string` | Why this decision was made (below). |

- **`facts`**: Every response that reached the rule engine carries the value of every feature and every built-in fact that an enabled rule of the live ruleset reads, computed for this event, with `null` for a missing value. Do not echo `event.*` fields, disabled rules' facts, or features no rule reads. Names that are not in the keyword table are not graded: echo them as `null` or leave them out. Each value is graded separately. Responses that did not reach the rule engine may omit `facts` or send `{}`.
- **`explanation`** (`string`, required on every money event): a human-readable explanation of why this decision was made, faithful to the rules and facts that produced it. It is not scored.
- For every non-money event, the correct response is:

```json
{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
```

Enum values must match exactly (upper case, underscores). Fields not listed here are ignored.

### §8.3 Reason codes

| Code | Meaning |
| :--- | :--- |
| **Fraud families (used by rules)** | |
| `ACCOUNT_TAKEOVER` | Someone other than the customer has taken control of the account and is moving money out. |
| `MULE_ACTIVITY` | An account is being used to receive and pass on stolen money. |
| `SOCIAL_ENGINEERING_SCAM` | The real customer is sending money because a criminal tricked them. |
| `CARD_TESTING` | A stolen card is being tried with small charges before larger ones. |
| `DORMANT_REACTIVATION` | A long-inactive account is suddenly woken up and emptied by someone else. |
| `NONE` | Nothing to report. |
| **System codes (set by the pipeline, never by rules)** | |
| `ACCOUNT_FROZEN` | The source account is frozen. |
| `INSUFFICIENT_FUNDS` | The available balance is lower than the amount. |
| `HOLD_CAPACITY_EXCEEDED` | The rules said `HOLD`, but this hour's analyst capacity was already used up. |

### §8.4 Error responses

An error has a status and the body `{"error":"<CODE>"}`, for example `400 {"error":"MISSING_FIELD"}`. Status and code are both graded.

| Status | `error` | When |
| :--- | :--- | :--- |
| `400` | `MALFORMED_JSON` | The body is not valid JSON, or not a JSON object. |
| `400` | `MISSING_FIELD` | A required field is absent, or present with the value `null`. |
| `400` | `INVALID_FIELD` | A field has the wrong type or an impossible value: non-integer or non-positive amount, unknown rail, a malformed timestamp, and so on. |
| `400` | `UNKNOWN_TYPE` | `type` is not one of the event types. |
| `400` | `UNKNOWN_SESSION` | The `session_id` has had no `SESSION_START`. |
| `400` | `UNKNOWN_ACCOUNT` | A money event's `account_id`, or the `counterparty.account_id` of an `INTERNAL` transfer, is not in `config.accounts`. |
| `409` | `PAYLOAD_MISMATCH` | A `seq` you already have arrives with a different payload. |
| `409` | `STALE_SEQ` | An event arrives after the night has already moved past its `seq` without it. |
| `422` | `COMPILATION_FAILED` | You could not turn the English of a valid `SESSION_START` or `RULES_UPDATE` into rules (Rule Language §1.8). Never the expected answer. |

Each invalid test event has exactly one problem. An invalid event (`400`) changes no state, is not stored, and does not take its `seq`'s turn: the grader later sends a valid event with that `seq`, or never does. A `422` is different: it does take its `seq`'s turn (Rule Language §1.8).
