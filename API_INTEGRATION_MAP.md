# API integration map

All private routes use the signed `moneymind_session` cookie and derive record ownership from the authenticated server session. State-changing requests with a browser Origin are subject to `AuthOriginMiddleware`.

| Method | Path | Purpose | Auth | Response |
|---|---|---|---|---|
| POST | `/api/auth/signup` | Create account | Public | Safe user profile, 201 |
| POST | `/api/auth/login` | Start session | Public | Safe user profile and HttpOnly cookie |
| GET | `/api/auth/me` | Restore session | Required | Safe user profile |
| POST | `/api/auth/logout` | End session | Cookie/origin protected | `{message}` |
| GET | `/health` | Process health | Public | `{status: "ok"}` |
| GET | `/ready` | Database readiness | Public | `{status: "ready"}`; database failure is an error |
| GET | `/api/transactions` | List owned transactions; accepts `page`, `page_size`, `category`, `transaction_type`, `search`, `start_date`, `end_date` | Required | `{items,total,page,pageSize}` |
| GET | `/api/transactions/{transaction_id}` | Read owned transaction | Required | Transaction object |
| POST | `/api/transactions/import` | Validate, deduplicate and persist imported rows | Required | Counts, invalid row details, saved transactions |
| PATCH | `/api/transactions/{transaction_id}` | Update supported transaction fields | Required | Updated transaction object |
| DELETE | `/api/transactions/{transaction_id}` | Delete owned transaction | Required | 204 |
| POST | `/api/statements/upload` | Parse CSV or supported PDF to preview rows | Required | `{fileName,fileType,headers,rows,suggestedMapping}` |
| GET | `/api/dashboard/summary` | Deterministic cash flow and category totals; accepts period/date filters | Required | Existing lifetime keys plus period KPI and freshness metadata |
| GET | `/api/analytics/kpis` | Period-aware income, expenses, savings, comparison and transaction metrics | Required | `{metrics,meta}`; supports stale-aware periods |
| GET | `/api/analytics/monthly` | Monthly income, expenses, net and savings rate | Required | `{items,meta}`; `months` supports 3, 6 or 12 |
| GET | `/api/analytics/categories` | Expense category totals and prior-period comparison | Required | `{items,meta}`; income is kept separate |
| GET | `/api/analytics/weekday` | Average discretionary expenses by weekday | Required | `{items,excludedCategories,meta}` |
| GET | `/api/analytics/trend` | Period daily totals and rolling averages | Required | `{items,meta}` |
| GET | `/api/analytics/merchants` | Ranked normalized merchant spending | Required | `{items,meta}` |
| GET | `/api/analytics/largest` | Largest saved expenses in the selected period | Required | `{items,meta}` |
| GET | `/api/analytics/recurring` | Recurring payment patterns | Required | `{items,meta}` |
| GET | `/api/analytics/narrative` | Server-calculated period-over-period summary | Required | `{text,hasComparison,meta}` |
| GET | `/api/analytics/insights` | Period-specific savings, budget, anomaly and spending insights | Required | `{items,reason,meta}` |
| GET | `/api/analytics/overview` | Aggregated dashboard data from saved transactions and planning records | Required | KPIs, monthly/category/trend data, budget health, anomalies, forecast preview, insights and metadata |
| GET | `/api/insights` | Compatibility alias for period-specific insights | Required | `{items,reason,meta}` |
| GET | `/api/budgets` | List saved category limits with latest available month spending | Required | Array of `{category,monthlyLimit,spent,remaining,percentUsed}` |
| GET | `/api/budgets?details=true` | Return budget totals, per-category status, income source and period metadata | Required | `{items,totalBudget,totalSpent,nearOrOverCount,monthlyIncome,meta}` |
| PUT | `/api/budgets/{category}` | Create or update a category monthly limit | Required | Budget progress object |
| DELETE | `/api/budgets/{category}` | Delete an owned budget limit | Required | 204 |
| GET | `/api/goals` | List owned savings goals | Required | Array of goal objects |
| POST | `/api/goals` | Create a savings goal | Required | Goal object, 201 |
| PATCH | `/api/goals/{goal_id}` | Update an owned goal and progress | Required | Goal object |
| DELETE | `/api/goals/{goal_id}` | Delete an owned goal | Required | 204 |
| GET | `/api/preferences` | Load financial profile and app preferences | Required | `{profile,settings}` |
| PUT | `/api/preferences` | Save profile and preferences | Required | `{profile,settings}` |
| POST | `/api/ml/categorize` | Classify transaction descriptions with the saved v6 pipeline | Required | Array of `{predictedCategory,confidence,needsReview}` |
| POST | `/api/ml/anomalies` | Score selected owned transactions with the saved Isolation Forest | Required | Run counts and per-transaction model results |
| GET | `/api/ml/anomalies` | Load saved analysis and review state for the signed-in user's transactions | Required | Stored anomaly scores and latest review state |
| PATCH | `/api/ml/anomalies/{transaction_id}/review` | Persist an owned anomaly review | Required | 204 |
| GET | `/api/ml/budget-recommendations` | Recommend category limits using the saved random forest and profile/transaction data | Required | `{recommendations,generatedAt,source}`; requires profile income and demographic/financial inputs |
| POST | `/api/ml/forecast` | Produce an explicitly labeled weekday-average forecast when enough distinct expense dates exist | Required | Includes history coverage, stale status and forecast start date; it is a calculation, not the incompatible saved ML artifact |
| GET | `/api/wellness/score` | Calculate a score from saved transactions, budgets, goals and profile | Required | `{overall,level,components,factors,recommendations,source,period}`; period anchors to latest saved data |

The frontend uses server-side analytics for the overview and analytics pages and `/api/budgets?details=true` for budget totals. Period metadata indicates missing or stale data; when the current window is empty, the service anchors to the latest transaction period and labels it. Budget allowances in analytics are scaled to the number of calendar months in the selected period. Newly imported transactions are automatically submitted for anomaly analysis in batches of at most 500; an analysis failure is shown as a non-fatal warning after the import succeeds. Forecast values are displayed only with the weekday-baseline calculation label and stale-history context.

## Schema update

On backend startup, `Base.metadata.create_all()` adds missing tables without dropping or resetting existing tables. Repeatable PostgreSQL `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` statements add nullable anomaly-result fields and user account fields; no financial transaction data is deleted. Startup also normalizes email addresses and creates a case-insensitive unique index after rejecting duplicate normalized addresses. PostgreSQL results and data-preservation checks are recorded in `BACKEND_INTEGRATION_AUDIT.md` after execution.

## Run

From the repository root, with `.env` populated using the documented variables:

```powershell
venv\Scripts\python.exe -m uvicorn src.main:app --reload --port 8000
npm.cmd run dev
```

`DATABASE_URL`, `SESSION_SECRET` (32+ characters), optional `FRONTEND_ORIGINS`, optional `COOKIE_SECURE`, and frontend `VITE_API_BASE_URL` configure the integration. Do not commit `.env`.
