# Sales materials (Pakistan)

| File | What it is |
|---|---|
| `brochure.html` | One-page A4 brochure source (inline CSS, no external resources) |
| `brochure.pdf` | The brochure as PDF, rendered from the HTML (one page) |
| `demo-script.md` | 20-25 minute live demo script on the "BeaconTwin Demo" company, with objection handling |
| `outreach-messages.md` | WhatsApp (English and Roman Urdu), follow-ups, LinkedIn, cold email, referral request |

Prices in the brochure are copied from `web/lib/marketing.ts` (Starter Rs 9,999, Growth Rs 29,999, Enterprise from Rs 1,50,000 per month, excluding sales tax; founding offer 50% off for 12 months for the first 10 companies). If prices change there, update `brochure.html` and regenerate the PDF.

## Regenerate the PDF

From Git Bash, in the repository root:

```bash
"/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" --headless --disable-gpu --no-pdf-header-footer \
  --print-to-pdf="C:\\path\\to\\repo\\docs\\sales\\brochure.pdf" \
  "file:///C:/path/to/repo/docs/sales/brochure.html"
```

Check it is one page: `grep -a -o "/Count [0-9]*" docs/sales/brochure.pdf` should print `/Count 1`.
