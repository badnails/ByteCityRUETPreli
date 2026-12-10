# The Rule Language

> Extracted from `Night_Watch_Rule_Language.pdf` (§1.1–§1.8).

---

## §1 Overview

The bank's rules are a small, exact language. A ruleset holds rules. A rule has a condition, an outcome and a stop flag. Conditions compare facts with values using operators. The ruleset in force for an event is the one from `SESSION_START` or from the latest `RULES_UPDATE` before it.

The desk speaks its rules. Each rule arrives as one piece of English, its `text`, said the way a risk officer would explain it out loud: what to look for, and what to do when it is found. Only `version`, `default`, and each rule's `id`, `priority` and `enabled` arrive as JSON. The text never uses code names. It names every fact by its meaning, and every such meaning is defined in the keyword table (`04_keyword_table.md`, Rule Language §2). Your job is to:

1. link each phrase of the text to its keyword;
2. rebuild the exact rule (condition, outcome and stop) in the language of this section;
3. run it exactly.

Every text means exactly one rule. §1.7 lists the conventions the desk always follows to make sure of that.

---

## §1.1 Structure

What you receive:

```jsonc
// ruleset
{
  "version": "string",
  "default": { "decision": "decision", "reason": "reason" },
  "rules":   [ /* rule, ... */ ]
}

// rule
{
  "id":       "string",
  "priority": 10,        // integer
  "enabled":  true,      // boolean
  "text":     "English"
}
```

What a text means, written in this language:

```jsonc
// compiled rule
{
  "id":   "string",
  "when": /* condition */,
  "then": { "decision": "decision", "reason": "reason", "freeze": false /* boolean */ },
  "stop": false // boolean
}

// condition
{ "fact": "keyword", "op": "operator", "value": /* value */ }
| { "all": [ /* condition, ... */ ] }
| { "any": [ /* condition, ... */ ] }
| { "not": /* condition */ }
```

There are no feature declarations. Every feature of the contest is a keyword of the table, and a rule reads it by that keyword like any other fact.

Rulesets from the grader are always well-formed: exactly these fields, valid values, at most 5 levels of nesting, and texts that follow §1.7. You never need to validate a ruleset. A rule may, on purpose, mention something the keyword table does not define.

---

## §1.2 Ruleset and rule fields

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `version` | `string` | Ruleset name. For your logs only. |
| `default` | `object` | `{decision, reason}` used when no rule matches. |
| `id` | `string` | Unique within the ruleset. Echoed in `matched_rules`. Never mentioned in a text. |
| `priority` | `integer` | Lower is evaluated first. Ties are broken by `id` in ascending code-point order. |
| `enabled` | `boolean` | `false`: the rule is skipped completely. |
| `text` | `English` | The whole rule, said in words: its condition, its outcome and whether to stop. |

What the text says:

| Part | Type | Meaning |
| :--- | :--- | :--- |
| `when` | `condition` | When the rule matches (§1.3–§1.5). |
| `then.decision` | `enum` | `APPROVE`, `HOLD` or `DECLINE`. |
| `then.reason` | `enum` | A fraud family (Problem Statement §8.3) or `NONE`. |
| `then.freeze` | `boolean` | Only on `DECLINE` rules. Not said means `false`. |
| `stop` | `boolean` | If this rule matches, no later rule is evaluated. A stop rule that does not match has no effect. Always said. |

---

## §1.3 Conditions

| Form | True when |
| :--- | :--- |
| `{"fact": f, "op": o, "value": v}` | The comparison of fact `f` with `v` by operator `o` is true (§1.4). |
| `{"all": [c1, c2, …]}` | Every child is true. An empty `all` is `true`. |
| `{"any": [c1, c2, …]}` | At least one child is true. An empty `any` is `false`. |
| `{"not": c}` | The child is `false`. |

Every condition is exactly `true` or `false`. There is no third value and nothing ever raises an error.

---

## §1.4 Operators

| Operator | `value` | True when |
| :--- | :--- | :--- |
| `eq`, `neq` | same JSON type as the fact | Equal / not equal. Strings are compared exactly: case-sensitive, no trimming. |
| `gt`, `gte`, `lt`, `lte` | `integer` | Numeric comparison. The fact must be a number. |
| `in`, `not_in` | `array` | The fact equals one / none of the elements. An empty array: `in` is `false`, `not_in` is `true`. |
| `contains_any` | `array` of `string` | After Unicode NFC normalization and lower-casing of both sides, the fact contains at least one element as a substring. An empty array is `false`. |
| `is_missing` | ignored | The fact is missing or `null`. |

> **WANTED | MISSING FACTS AND TYPE MISMATCHES**
>
> For every operator except `is_missing`, the leaf is `false` if the fact is missing, `null`, or of a type the operator or value does not accept. This includes `neq` and `not_in`. A surrounding `not` then turns that `false` into `true`, and that is intended. Anything the keyword table does not define counts as missing. A fact that does not apply to the event (for example the merchant's category on a `TRANSFER`) is missing.

Types are strict. JSON has strings, numbers and booleans, and booleans are not numbers. So a rule that says "whether the payee is new equals the number 1" never matches, even when the payee is new:

```json
{ "fact": "counterparty.is_new", "op": "eq", "value": 1 }
```

In `in` and `not_in`, an element of a different type never equals the fact. `contains_any` on a fact that is not a string is `false`, and an empty-string element matches any present string. Every number in a ruleset and every numeric fact is a whole number and may exceed 32 bits.

---

## §1.5 Facts

A leaf's `fact` is a keyword of the table (`04_keyword_table.md`, §2), of one of three kinds. Anything else counts as missing.

### 1. Event fields: `event.<path>`

Any field of the current event by its dotted path: `event.amount`, `event.rail`, `event.memo`, `event.customer.segment`, `event.merchant.country`, `event.success`, and so on. A path that is absent in this event, or whose value is `null`, is missing. An empty string `""` is present. Array elements cannot be addressed.

### 2. Built-in facts

| Fact | Type | Value |
| :--- | :--- | :--- |
| `account.balance` | `integer` | What the customer could still spend from `account_id` just before this event. Money-out events only. |
| `txn.hour` | `integer` | The hour a clock in Dhaka showed when the event happened, `0–23`. Money-out events only. |
| `txn.geo_is_home` | `boolean` | `geo` is exactly `customer.home_geo`. Money-out events that carry a `geo`; missing on the others. |
| `txn.amount_pct_of_monthly_avg` | `integer` | `floor(amount * 100 / max(1, avg_monthly_out))`. Money-out events only. |
| `counterparty.is_new` | `boolean` | `first_seen` is `null`. `TRANSFER` only. |
| `counterparty.first_seen_days` | `integer` | How many days ago, counted on a calendar in Dhaka, the customer first paid this payee. Missing if `first_seen` is `null`. `TRANSFER` only. |
| `counterparty.confirmed_fraud` | `boolean` | The bank's analysts have confirmed this payee as a fraudster (Problem Statement §10.4). `TRANSFER` only. |
| `counterparty.mins_since_beneficiary_add` | `integer` | Full minutes that had passed, when this event happened, since this customer last added this payee as a beneficiary (`beneficiary.account_id` equal to `counterparty.account_id`). Missing if never. `TRANSFER` only. |

### 3. Features: `f.<name>`

A value computed from the night's history, such as a count, a sum or "minutes since". Every feature is a keyword of the table, and a rule reads it by that keyword like any other fact (§1.6).

---

## §1.6 Features

The keyword table (`04_keyword_table.md`, §2) defines every feature of the contest. Each definition says:

- what is counted or measured, and which event types count;
- the filter, if any, and the key that is shared with the current event;
- the window in minutes, and whether the current event counts;
- the value when nothing counts.

There are no other features, and a ruleset cannot declare its own.

### How a feature is computed

1. **History** is every valid, non-duplicate event already processed in this night, in `seq` order, whatever decision it got. Events you never processed (lost, invalid, duplicates) are not in it. "Earlier" in the table means: in the history.
2. A feature sees everything that already happened tonight, including events from before the `RULES_UPDATE` whose rule first reads it, and whatever ruleset was live when they arrived. Decisions you already made never change.
3. A past event counts only if it has the same value as the current event at the feature's key (the same account, customer, card, device or payee account). If the current event has no value there, the feature is missing. A past event with no value there never counts.
4. "In the `W` minutes before this event (both ends of the window included)" means its `ts` lies in `[t - W, t]`, where `t` is this event's `ts`. Minutes "since" are whole minutes, rounded down.
5. A rule that mentions something the table does not define (a risk score, a count over a window the table doesn't have) reads a missing fact. Never compute it yourself.
6. Features are only computed for events that reach the rule engine (step 4 of Problem Statement §10.2).

> **STREET TIP | THE DESK'S NOTES**
>
> The reason codes and memos may suggest what a rule is for. That is context; the text decides. Where the two seem to differ, enforce the text exactly, even when it looks like a mistake. Adding fraud checks of your own, however sensible, makes your answers wrong.

---

## §1.7 How the desk speaks

The wording is free, and it changes from rule to rule and from one ruleset to the next: the same rule may be said differently after an update, outcome first or last, in one sentence or two. Only the meaning is fixed. The desk always keeps these conventions:

| What | How it is said |
| :--- | :--- |
| **Names** | Never a code name (no fact, feature, field or event-type keyword, no rule id). Everything is named by its meaning, with enough detail that exactly one keyword of the table fits: "the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 10 minutes before this one" is `f.out_count_10m`. Outgoing payments are always said with their four kinds. |
| **Numbers** | In digits, exactly as in the rule: `50000`, `60`, `-5`. Never spelled out, rounded, abbreviated (`50k`, "an hour") or with separators. "Taka" or "minutes" may follow. |
| **Open text values** | Memo words, names, places, merchant and biller categories, reset methods: in double quotes, exactly, with case, spacing and Bangla kept: `"Cash"`, `"GROCERY"`. |
| **Published enum values** | Rails, segments, age bands, entry modes, verdicts may be said in plain words that fit exactly one value: "sent by RTGS", "elderly customers", "aged 60 or more" for `"60+"`. |
| **Types** | Booleans are `true` / `false`; `null` is `null`. When a value's type differs from what the fact holds, the type is named: "the number 1", "the string \"7000\"". |
| **Boundaries** | `gte`: "X or more", "at least X". `lte`: "X or less", "no more than X". `gt`: "more than X". `lt`: "less than X". Never "over", "under", "above", "below", "up to", "within", "between", "around", "about", or anything vague. |
| **Not and missing** | `neq`: "is not equal to", "is something other than". `not`: "it is not the case that …", said once over the whole group it covers. `is_missing`: "is missing or null". "Unless" is never used. |
| **Lists** | Every element, in order: "is one of", "is none of", also for a list of one element ("is none of these: \"BD\""); "is not equal to" is only ever `neq`. `contains_any`: "contains any of these, ignoring case: …". An empty list or group is said as one, with what it gives: "one of an empty list of values, which is never true", "all of an empty list of conditions are met, which is always true". |
| **Grouping** | Never a bare "A and B or C". Nested `all` / `any` are said as "both … and …", "either … or …", "all of these: …", "any one of these: …", or a spoken list ("three things: …"). |
| **Nothing extra** | Every part of the condition is said, and nothing else: no purpose ("this one is about SIM swaps"), no extra condition. |

The outcome is always said completely, once, with these words (the form may vary, never the word):

| Part | Words |
| :--- | :--- |
| **Decision** | `approve it` · `hold it (for the analysts)` · `decline it`. Said even when it equals the default. |
| **Reason** | "as an account takeover", "as mule activity", "as a social engineering scam", "as card testing", "as a dormant reactivation"; `NONE`: "with no fraud reason". |
| **Freeze** | `true`: "and freeze the account". Otherwise nothing is said. |
| **Stop** | `true`: "and don't check any further rules". `false`: "and keep checking the rest". Always said. |

The words `"stop"`, `"block"`, `"reject"`, `"flag"` and `"allow"` are never used for an outcome.

### Example (Night 0, P-03)

The ruleset of `SESSION_START` (`seq` 1):

```json
"rules": {
  "version": "R-1",
  "default": { "decision": "APPROVE", "reason": "NONE" },
  "rules": [
    {
      "id": "R-ATO-02",
      "priority": 10,
      "enabled": true,
      "text": "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."
    }
  ]
}
```

The `RULES_UPDATE` at `seq` 5 is a complete new ruleset. The same rule is said again in other words, and a new rule reads failed logins in the last 45 minutes, a feature no earlier rule read. It still counts every failed login of the night so far:

```json
{
  "session_id": "S-014",
  "seq": 5,
  "type": "RULES_UPDATE",
  "ts": "2026-12-10T23:10:00+06:00",
  "received_at": "2026-12-10T23:10:00+06:00",
  "rules": {
    "version": "R-2",
    "default": { "decision": "APPROVE", "reason": "NONE" },
    "rules": [
      {
        "id": "R-ATO-02",
        "priority": 10,
        "enabled": true,
        "text": "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
      },
      {
        "id": "R-ATO-03",
        "priority": 20,
        "enabled": true,
        "text": "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
      }
    ]
  }
}
```

The correct answer is the plain ACK. In the language of this section, the two rules of `R-2` are:

```json
[
  {
    "id": "R-ATO-02",
    "when": {
      "all": [
        { "fact": "f.mins_since_sim_swap", "op": "lte", "value": 60 },
        { "fact": "counterparty.is_new", "op": "eq", "value": true },
        {
          "any": [
            { "fact": "event.amount", "op": "gte", "value": 50000 },
            { "fact": "f.out_count_10m", "op": "gte", "value": 1 }
          ]
        }
      ]
    },
    "then": { "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": true },
    "stop": true
  },
  {
    "id": "R-ATO-03",
    "when": {
      "all": [
        { "fact": "f.failed_logins_45m", "op": "gte", "value": 2 },
        { "fact": "f.mins_since_sim_swap", "op": "lte", "value": 60 }
      ]
    },
    "then": { "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER" },
    "stop": false
  }
]
```

---

## §1.8 When a ruleset cannot be compiled: 422

- **Success.** Answer the plain ACK of Problem Statement §8. How you represent the compiled rules inside your service is up to you; only the answers they produce are graded.
- **Failure.** If you cannot compile a ruleset, answer `422 {"error":"COMPILATION_FAILED"}`. The event still takes its `seq`'s turn, and a duplicate of it gets the same `422`. After a failed `SESSION_START` the night exists with its config and accounts but no rules: every event that reaches the rule engine gets the ruleset's default. After a failed `RULES_UPDATE` the previous ruleset stays in force.
- **What it costs.** The expected answer is always the ACK, so a `422` fails that event's checks, and every later answer is graded against the correct rules. A wrong or missing translation therefore costs marks through wrong decisions and wrong facts, on every event it touches.
- Compiling counts towards the 8-second limit of that request.
