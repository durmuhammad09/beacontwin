# Onboarding a new customer

What is in this folder:

| File | For | What it is |
|---|---|---|
| `BeaconTwin-data-template.xlsx` | the customer | The Excel workbook they fill in (also downloadable in the app: Data Management → Import) |
| `getting-started.md` | the customer | First day and daily routine, in English |
| `getting-started-roman-urdu.md` | the customer | The same guide in Roman Urdu |

The template is generated from `core/import_workbook.py`: after changing a sheet or column there, run
`py scripts/make_import_template.py` (it also refreshes the copy in `web/public/downloads/`).

## Steps for us (free data import)

1. **The customer signs up** (or we register the company for them) and becomes its OWNER.
2. **They add us as a user**: Administration → Users, our email, role **ADMIN**. We never ask for their password.
3. **They send the filled-in workbook.** Check it first; nothing is sent anywhere:

   ```powershell
   py scripts\import_workbook.py customer.xlsx --check
   ```

   Every problem is listed with its sheet, row and column. Fix small things ourselves (a typo in a code); send
   anything about meaning back to the customer.
4. **Import it** into their company (the API must be running; use the https:// address of the server):

   ```powershell
   $env:IMPORT_PASSWORD = "<our password for that company>"
   py scripts\import_workbook.py customer.xlsx --email our-admin@... --api https://<server> --base-currency PKR
   Remove-Item Env:IMPORT_PASSWORD
   ```

   The company comes from the login, so the data can only land in the company that invited us. Sheets go in the
   order Locations, Suppliers, Products, Supplier Offers, Stock, Sales History; each is all-or-nothing, and
   running the command again updates rows instead of duplicating them.
5. **Run the nightly job** for them (Alerts → "Run the nightly job now"), open Overview and Alerts, and check that
   the numbers look sensible: product count, stock value, a few products' days of cover.
6. **Walk them through it** with `getting-started.md` (or the Roman Urdu version) on a call.
7. **Remove our user** from their company when they no longer need us (Administration → Users), or keep it only
   with their written agreement.

## Currency and security

- The base currency and the exchange rates are under Administration → Settings (ADMIN / OWNER);
  `--base-currency` above sets it during the import.
- Every user switches two-step sign-in on under My account (user menu, top right). Recommend it on the
  onboarding call, at least for the owner and admins.

## When someone cannot sign in

- **Forgot their password:** "Forgot password?" on the sign-in page emails them a link (needs email set up).
- **A team member:** their owner can email them a reset link or set a temporary password under
  Administration → Users.
- **The owner is locked out** (and email is not set up yet): on the server, after checking who is asking (call them
  back on the number you have on file), run `py scripts/reset_password.py --email <owner's email>` and give them the
  temporary password it prints. Ask them to change it under My account.
