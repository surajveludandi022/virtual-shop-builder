# Virtual Shop Builder

This project serves the exact provided HTML templates from `/static` and connects them to a Flask + SQLite backend.

## Project structure

```text
virtual-shop-builder/
├── backend/
│   ├── app.py
│   ├── database.db
│   └── requirements.txt
├── static/
│   ├── index.html
│   ├── marketplace.html
│   └── store.html
├── .env.example
├── Procfile
├── README.md
└── start.sh
```

## Run locally

1. Install dependencies:

   ```bash
   pip install -r backend/requirements.txt
   ```

2. Start the backend:

   ```bash
   python backend/app.py
   ```

3. Open:

   ```text
   http://127.0.0.1:5000/
   ```

## Demo login

- Email: `owner@burgerhouse.com`
- Password: `burger123`

## Notes

- `index.html`, `marketplace.html`, and `store.html` are served exactly from `/static`.
- The backend seeds the shops used by the marketplace template: `burgerhouse`, `pizzapalace`, `sushizen`, and `bakebloom`.
- If Razorpay keys are not configured, the payment flow uses a mock success path but still calls the same backend verification endpoints used by the template.

## Optional environment variables

- `SECRET_KEY`
- `PORT`
- `RAZORPAY_KEY_ID`
- `RAZORPAY_KEY_SECRET`
- `APP_BASE_URL`
- `SMTP_HOST`
- `SMTP_PORT`
- `SMTP_USERNAME`
- `SMTP_PASSWORD`
- `SMTP_FROM_EMAIL`
- `SMTP_FROM_NAME`
- `SMTP_REPLY_TO`
- `SMTP_USE_TLS`
- `SMTP_USE_SSL`
- `SMTP_TIMEOUT`

## Order confirmation emails

The backend can now send an email automatically when an order becomes confirmed:

- successful UPI payment
- COD confirmation
- dashboard status change into `Confirmed`

Email delivery is optional and uses standard SMTP, so you can connect Gmail app passwords, Brevo SMTP, SendGrid SMTP relay, Mailgun SMTP, or a custom mail server.

1. Copy `.env.example` to `.env`
2. Fill in the SMTP values
3. Restart `python backend/app.py`

If SMTP is configured later, you can also resend a confirmation email for a confirmed order from the dashboard order details modal.
