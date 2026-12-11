# Marion Plumbing Services

Online shop and point of sale for a Kenyan plumbing-hardware business with several branches.

- **Storefront** (`frontend/`): vanilla JS + Bootstrap. Live stock per branch, flash sales, job planner,
  verified-buyer reviews, back-in-stock alerts, M-Pesa and WhatsApp ordering.
- **API** (`api/`): FastAPI with async psycopg. Dynamic pricing, checkout, delivery quotes, customer accounts.
- **Back office** (`backoffice/`): Django staff admin mounted at `/backoffice/` (orders, stock, branches,
  flash sales, reviews, alerts).
- **ML** (`ml/`): scikit-learn pipelines for dynamic pricing and recommendations.
- **Database** (`database/schema.sql`): PostgreSQL, schema `marion`.

## Run locally

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt     # or .venv/bin/pip on Linux/macOS
cp .env.example .env                              # fill in DATABASE_URL and the secrets
python -m ml all                                  # create the schema, seed data, train the models
python backoffice/manage.py init_backoffice       # back-office tables, staff roles, static files
python backoffice/manage.py createsuperuser
python -m api                                     # http://localhost:8000
```

Tests: `pytest` (needs a running database).
