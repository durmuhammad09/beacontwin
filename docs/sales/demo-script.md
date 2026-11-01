# BeaconTwin live demo script (20-25 minutes)

Demo company: **BeaconTwin Demo** (13 products, 4 locations, 5 suppliers: Karachi Components, Lahore Metals, Shenzhen Electronics, Dubai Packaging, Faisalabad Textiles). Seeded by `scripts/seed_demo.py`.

Before the call: log in, open the app at `/overview`, check the data is loaded, close other tabs, keep WhatsApp and the price sheet handy. Never present demo numbers as results a customer will get; say "this is sample data".

Rule for the whole call: talk about THEIR stock first, the screen second. If they mention a pain, jump to the page that answers it.

## 1. Opening questions (3 minutes)

Ask, and write the answers down. You will repeat their words later.

1. What do you sell or make, and from how many warehouses or shops?
2. How many products (SKUs) do you plan roughly? 500? 5,000?
3. How do you decide today what to reorder? Who does it, and in which Excel file?
4. When did you last run out of a fast-moving item? What happened?
5. Do you throw away or discount stock because it expired or did not move? (Pharma and food: how do you track batches and expiry today?)
6. Which supplier worries you most? Do they deliver late?
7. Who else must be in the decision?

Then say: "I will show you in 20 minutes what BeaconTwin does, using sample data. At the end, we can do the same on your own Excel."

## 2. Click path

### Overview (2 min)
Open **Overview**.
- Say: "This is the first screen your manager opens in the morning. At-risk products, risky suppliers, purchase orders waiting for approval. No one has to prepare a report."
- Tie to pain: "You told me [their words, e.g. 'we find out about stock-outs from the customer']. Here the warning comes first."
- Point at the location switch: every report can be for the whole network or one location.

### Inventory Risk (3 min)
Open **Inventory Risk**.
- Show products sorted by risk and the days of stock left.
- Say: "A product can look fine in total but be nearly gone at one warehouse. Switch location and you see it."
- Ask: "In your Excel, how long does it take to see this for one branch?"

### Expiry Risk (3 min)
Open **Expiry Risk**. Use ADH-120 Industrial Adhesive, which has expiring lots.
- Show lots and their expiry dates; stock that will expire before it can be used.
- Say: "Shipments take the earliest-expiring lot first, expired stock is left out of planning, and you see what is about to be wasted while you can still discount or move it."
- For pharma and food prospects, spend extra time here. For manufacturers, keep it short.

### Supplier Risk (3 min)
Open **Supplier Risk**. Mention the five suppliers (Karachi Components, Lahore Metals, Shenzhen Electronics, Dubai Packaging, Faisalabad Textiles).
- Show reliability, on-time delivery, spend concentration, single-sourced products.
- Show **alternative suppliers** for a product: ranked by reliability, speed and landed cost, and whether each can deliver before stock runs out.
- Say: "If a supplier is late, you see which products are affected and who else can supply."
- Ask: "Which of your suppliers would you want to see here first?"

### Forecast (2 min)
Open **Forecast**, pick a product such as MTR-100 Electric Motor.
- Show the forecast with its range and the accuracy tracking.
- Say: "It does not just predict; it tracks how accurate past forecasts were, so you know how much to trust it."
- Do not promise any accuracy number.

### Replenishment and Purchasing (3 min)
Open **Replenishment**, then **Purchasing**.
- Show reorder point, safety stock and suggested quantity, rounded to the supplier's minimum order quantity.
- Create or open a purchase order and show the approval step.
- Say: "This replaces the Excel formula and the phone call. The system suggests, your team approves."
- If the prospect is a manufacturer: open the **Bill of materials** for MTR-100 and show where PCB-500 Controller PCB is used and which products are affected if it is short.

### Simulator and Scenarios (3 min)
Open **Simulator**.
- Run: supplier delay for a product, for example "Lahore Metals fails for 14 days".
- Show the day-by-day stock line and the stock-out date. Save it as a scenario.
- Say: "Before the problem happens, you test it. Save the scenario and compare it with another."

### AI Analyst (3 min)
Open **AI Analyst**. Ask these (all are supported question types):
1. "Which products will run out first?"
2. "What should I reorder?"
3. "What will expire this month?"
4. "Which supplier is the riskiest?"
5. "What if Lahore Metals fails for 14 days for BLT-410?"

Optional extras: "Alternative supplier for VLV-950", "Where is BRG-300 used?", "What should we do this week?"
- Say: "Plain English, answered from your own data. Numbers in the answer come from the calculated facts, and your data stays in your company's workspace."
- If the prospect prefers Urdu, say honestly that the app is in English today (see objections).

## 3. Objections

**1. "It is too expensive."**
Starter is Rs 9,999 per month, excluding sales tax. Ask what one stock-out, one expired batch or one day of a planner's time costs them. Mention the 14-day free trial (no risk), yearly = pay 10 months, and the founding offer: 50% off for 12 months for the first 10 companies. Do not promise savings figures.

**2. "We use Excel and it works."**
"Excel is a good start, and we keep it: you import your Excel, and you can export back to CSV. What Excel cannot do is warn you. It does not tell you tomorrow that a product runs out in 9 days, or that a batch will expire." Offer to import one of their sheets and show it.

**3. "Our data is messy."**
"Almost everyone's is. We import your Excel for free and tell you what needs cleaning. You do not have to fix it before the demo." Ask for a sample of 20 to 50 rows, in any format.

**4. "Is our data safe?"**
Each company's data is isolated from every other company. Sign-in supports MFA and SSO. Stock changes are recorded in an audit trail (who, when, why). Do not claim certifications that we do not hold. Offer a written answer if their IT team asks.

**5. "We already have an ERP."**
"Fine. The ERP records what happened; BeaconTwin looks forward: what will run out, what will expire, which supplier is a risk. You import from the ERP's Excel or CSV export, or use the API on the Growth plan." Do not criticise their ERP.

**6. "Internet and load-shedding are a problem."**
It is a web application, so it needs internet, like their email or WhatsApp. Planning decisions are made in the office, not at the shelf. If their connection is down, work continues in the warehouse as it does today, and they update later. Be honest: no offline mode.

**7. "Do you have Urdu?"**
Be honest: the app and the analyst are in English today. Most planners already use English item codes and Excel headers. You can run the demo and training in Urdu or Sindhi in person or over WhatsApp. Ask whether the people who would use it can work in English; if not, note it and tell the owner.

**8. "I have to ask the owner."**
"Of course. May I join a 15-minute call with the owner, or shall I send a one-page summary he can read in two minutes?" Send the brochure PDF on WhatsApp the same day, and agree on a date for the follow-up before ending the call.

## 4. Close (2 minutes)

1. Recap their three pains in their own words, and which screen answered each.
2. "The next step is simple: send me your Excel with products, stock and suppliers. We import it free, and show you the same screens on your own data."
3. Offer: 14-day free trial; first 10 companies in Pakistan get 50% off for 12 months in return for honest feedback and a short case study; yearly = 10 months; bank transfer in PKR; prices exclude sales tax.
4. Agree a date: "Can you send the file by [day]? Then we demo on your data on [day]."
5. After the call: send the brochure, a thank-you message, and the agreed date on WhatsApp.

Contact: beacontwin.sales@gmail.com, WhatsApp +92 304 8230266.
