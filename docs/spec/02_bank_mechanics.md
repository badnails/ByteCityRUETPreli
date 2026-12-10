# Bank Mechanics & Scoring

> Extracted from `Night_Watch_Problem_Statement.pdf` (§10–§11).

---

## §10 Bank Mechanics

### §10.1 Money in, money out

Only two event types bring money into an account: `SALARY_CREDIT` and `REMITTANCE_IN`. Every other event type that carries an amount takes money out of the customer's account; this document calls those **money-out events**. **Money events** are both kinds together.

- Each `A-` account starts the night with the balance in `config.accounts`.
- The **available balance** is what is left after every approved debit, every reserved hold and every credit so far.
- `APPROVE` on a money-out event debits the amount. `HOLD` reserves it, which lowers the available balance until an analyst decides. `DECLINE` changes nothing.
- Money coming in is always credited, even into a frozen account.
- An approved `INTERNAL` transfer credits the receiving `A-` account immediately. A held one credits it only if an analyst later says `LEGIT`.

### §10.2 The decision pipeline

Every valid, new money event goes through these steps in this order. The first step that produces a response ends the pipeline, except that steps 5–7 always follow step 4.

1. **Money coming in.** Credit the amount; respond `APPROVE` with `["NONE"]`. No rules.
2. **Frozen account.** `account_id` is frozen: `DECLINE` with `["ACCOUNT_FROZEN"]`.
3. **Funds.** Available balance lower than `amount`: `DECLINE` with `["INSUFFICIENT_FUNDS"]`.
4. **Rule engine.** Evaluate the live ruleset (Rule Language §1).
5. **Hold capacity.** The decision is `HOLD` and this hour's capacity is used up: the decision becomes `APPROVE` and `reason_codes` becomes `["HOLD_CAPACITY_EXCEEDED"]`. `matched_rules` does not change.
6. **Freeze.** The final decision is `DECLINE` and any matched `DECLINE` rule has `"freeze": true`: `actions = [{"type":"FREEZE","account_id":<account_id>}]` and the account is frozen. Otherwise `actions = []`.
7. **Apply and store.** Apply the money effect, set `balance_after`, and store the response under its `seq`.

Responses from steps 2 and 3 have `matched_rules: []` and `actions: []` and are stored like any other response. Non-money events skip all of these steps.

### §10.3 HOLD and analyst capacity

- The analysts can take at most `hold_capacity_per_hour` holds in each hour, by the Dhaka clock, in which the held events happened. Only final `HOLD`s use capacity; a `HOLD` turned into `APPROVE` at step 5 does not.
- Capacity never comes back during that hour, not even when an analyst resolves a hold.

### §10.4 Analyst verdicts

An `ANALYST_VERDICT` names an earlier event by `ref_seq`.

- If your stored decision for that event was `HOLD` and the hold is still open: `FRAUD` returns the reserved amount to the sender (released); `LEGIT` turns the reservation into a final debit (captured), and on an `INTERNAL` transfer credits the receiving account.
- In every other case the verdict has no money effect: the event was not a `HOLD`, was already resolved, was never processed, was given up, is still in the future, or is not a money event.
- A `FRAUD` verdict on a `TRANSFER` also tells you that its payee (`counterparty.account_id`) is a fraudster, whatever you decided about that transfer. From then on, `counterparty.confirmed_fraud` is `true` for every transfer to that payee. A repeated verdict changes nothing more.

### §10.5 FREEZE

- Every later money-out event from a frozen account is declined at step 2. Money coming in is not affected.
- A freeze lasts for the rest of the night and cannot be undone.

---

## §11 Scoring

Your service is scored by comparing its responses with the expected responses on the hidden nights. Each graded field of each response is one check: the HTTP status or error code, `decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after`, and every value inside `facts`. Every check belongs to exactly one dimension.

| Dimension | Marks |
| :--- | :---: |
| Facts & features | 18 |
| Rule engine | 14 |
| Concurrency | 12 |
| Out-of-order handling | 12 |
| Consequences (Taka) | 12 |
| Ledger | 10 |
| Idempotency | 9 |
| Validation | 7 |
| Isolation | 6 |
| **Total** | **100** |

$$\text{Dimension marks} = \text{marks} \times \frac{\text{checks passed in that dimension}}{\text{checks in that dimension}}$$

- **Graded against your own night.** After a wrong answer your night goes a different way. Every later answer is compared with what a correct service would answer given your earlier answers, so one mistake is not counted again on every later event. A duplicate must repeat your own first answer.
- **Rules are graded by their effect.** There is no separate mark for translating the English; a mistranslated rule loses marks wherever it changes a decision, a reason, a matched rule or a fact.
- **Each night is scored on its own**, so one bad night costs at most that night's checks.

### §11.1 Taka saved

On every night with fraud in it:

$$\text{Saved} = \text{Taka of fraud you held or declined} - 1.5 \times \text{Taka of legitimate payments you held or declined}$$

Your night's Taka score is $\text{Saved}_{\text{you}} / \text{Saved}_{\text{correct service}}$, kept between 0 and 1. Consequence marks are the average over the fraud nights $\times 12$. Declining everything scores 0. Applying the official rules exactly scores 1, even on the nights where those rules miss some fraud or stop an honest customer.

### §11.2 Ranking

1. Total score.
2. Total Taka saved.
3. Your explanation video.
