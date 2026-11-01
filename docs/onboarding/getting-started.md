# Getting started with BeaconTwin

Welcome. This guide takes you from your first sign-in to a working daily routine. Most companies are set up in one
day: the slow part is collecting the data, and we can do the import for you.

## 1. First sign-in (owner)

1. Sign in with the email and password you registered with.
2. Turn on **two-step sign-in (MFA)**: open the menu under your name (top right), **My account and security**, and
   follow the steps with an authenticator app on your phone. Save the recovery codes it shows. Ask your admins to do
   the same.
3. Check your **base currency** under **Administration → Settings** (for example **PKR**): prices and stock values
   are shown in it. If you buy or sell in other currencies (USD, CNY, AED), add their exchange rates on the same page
   under **Exchange rates**.

## 2. Invite your team

Open **Administration → Users** and add the people who will use BeaconTwin. Each person gets one role:

| Role | Can |
|---|---|
| Owner | Everything, including users and billing |
| Admin | Manage data, settings, alert rules and purchase orders |
| Buyer | Create and submit purchase orders |
| Viewer | See everything, change nothing |

Everyone signs in with their own email. Do not share one login.

## 3. Bring in your data

Download the **Excel template**: in the app, **Data Management → Import**, link "Download the Excel template".
It has one sheet per kind of data, with a grey row that explains every column and a few example rows.

| Sheet | What to put in | Needed? |
|---|---|---|
| Locations | Your warehouses, branches, shops, factories | Yes |
| Suppliers | Who you buy from, their usual delivery time and on-time % | Yes |
| Products | Every item you stock: code, name, selling price, unit, main supplier | Yes |
| Stock | How much of each product you have today, at each location | Yes |
| Sales History | Units sold per product, per location, per day (6-12 months is ideal) | Strongly recommended |
| Supplier Offers | Products you can buy from more than one supplier, prices, minimum orders | Optional |

Tips:

- Use the **same codes everywhere**. The Product Code on the Stock sheet must match the Products sheet.
- **Delete the example rows** before adding your own.
- **Batch and expiry** (pharma, food): set Track Batches = yes on the product, and enter one Stock row per batch,
  with its Batch / Lot and Expiry Date.
- Most ERP and accounting systems can export items, stock and sales to Excel. Copy those columns into the template.
- You do not need everything on day one. Locations, Suppliers, Products and Stock are enough to see your stock risk.

Then **send the filled-in file to us** (beacontwin.sales@gmail.com or WhatsApp +92 304 8230266) and we import it,
free of charge. Or import it yourself: save one sheet at a time as CSV and use **Data Management → Import**. Each
import is all-or-nothing: if a row has a problem, nothing is saved, and every problem is listed by row.

## 4. Your first results

BeaconTwin recalculates every night: forecasts, risk, reorder suggestions and alerts. To see results straight away
after an import, an admin can open **Alerts** and press **Run the nightly job now**.

Your company already has the **recommended alert rules**: stock-out within 7 days, below reorder point, late
purchase orders, supplier reliability drop, demand spike, and stock expiring within 30 days. They appear on the
**Alerts** page. To receive them by email, open **Alerts → Rules** and edit a rule.

## 5. A daily routine (10 minutes)

1. **Overview**: the overall risk, how many products need reordering, and where you are short.
2. **Alerts**: work through new alerts. Acknowledge the ones you are handling; they close by themselves when the
   problem is gone.
3. **Replenishment**: what to order, how much, and from whom. Turn suggestions into purchase orders under
   **Purchasing**.
4. **Expiry Risk** (batch-tracked products): batches that will expire before they are sold, so you can move or
   discount them in time.

Once a week:

- **Supplier Risk**: which suppliers are slow or unreliable, and where you depend on a single supplier.
- **Forecast Accuracy**: how well the forecasts matched real sales, so you know which numbers to trust.
- **Simulator / Scenarios**: test a "what if", for example "our main supplier is closed for two weeks".
- **AI Analyst**: ask in plain English, for example "What should I reorder this week?" or "Which products will
  run out first?".

## 6. Keep the data fresh

The forecasts are only as good as the sales history. Upload new sales regularly (weekly is fine), and do a stock
count upload whenever you count. Receiving purchase orders in BeaconTwin updates stock by itself.

## Help

WhatsApp +92 304 8230266 or beacontwin.sales@gmail.com. Send a screenshot when something looks wrong.
