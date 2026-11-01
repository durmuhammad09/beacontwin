# BeaconTwin: shuru kaise karein

Khush aamdeed. Yeh guide pehle login se le kar roz ke kaam tak le jati hai. Zyada tar companies ek din mein tayyar ho
jati hain. Sab se zyada waqt data jama karne mein lagta hai, aur import hum aap ke liye kar dete hain.

## 1. Pehla login (owner)

1. Jis email aur password se register kiya tha, us se login karein.
2. **Two-step sign-in (MFA)** on karein: upar daayein apne naam wala menu kholein, **My account and security**, aur
   phone ki authenticator app ke saath steps poore karein. Jo recovery codes dikhein unhein sambhaal kar rakhein.
   Apne admins se bhi yahi karwayein.
3. **Administration → Settings** mein apni **base currency** dekh lein (misaal: **PKR**). Qeematein aur stock ki
   value isi mein dikhti hain. Agar aap doosri currency (USD, CNY, AED) mein kharidte ya bechte hain, to usi page
   par **Exchange rates** mein un ke rates daal dein.

## 2. Apni team ko shamil karein

**Administration → Users** mein un logon ko add karein jo BeaconTwin istemal karenge. Har shakhs ka ek role hota hai:

| Role | Kya kar sakta hai |
|---|---|
| Owner | Sab kuch, users aur billing samet |
| Admin | Data, settings, alert rules aur purchase orders |
| Buyer | Purchase orders banana aur bhejna |
| Viewer | Sab kuch dekh sakta hai, badal kuch nahi sakta |

Har shakhs apni email se login kare. Ek login mil kar istemal na karein.

## 3. Apna data laayein

**Excel template** download karein: app mein **Data Management → Import**, phir "Download the Excel template".
Is mein har qisam ke data ka alag sheet hai. Har sheet mein ek grey row har column ki wazahat karti hai, aur kuch
misaal ki rows bhi hain.

| Sheet | Kya likhna hai | Zaroori? |
|---|---|---|
| Locations | Godown, branches, dukaanein, factory | Haan |
| Suppliers | Jin se aap maal lete hain, unki delivery ke din aur waqt par delivery ka % | Haan |
| Products | Har item: code, naam, bechne ki qeemat, unit, main supplier | Haan |
| Stock | Aaj har product kitna hai, har location par | Haan |
| Sales History | Har product, har location, har din kitna bika (6-12 mahine behtar hai) | Bohot faidamand |
| Supplier Offers | Jo product ek se zyada supplier se milta hai, qeemat, kam se kam order | Ikhtiyari |

Mashware:

- **Har jagah ek hi code** likhein. Stock sheet par Product Code wohi ho jo Products sheet par hai.
- Apna data daalne se pehle **misaal wali rows mita dein**.
- **Batch aur expiry** (pharma, food): product par Track Batches = yes likhein, aur Stock sheet par har batch ki alag
  row banayein, us ke Batch / Lot aur Expiry Date ke saath.
- Zyada tar ERP aur accounting software items, stock aur sales Excel mein nikal dete hain. Wahan se columns copy
  karke template mein paste kar dein.
- Pehle din sab kuch zaroori nahi. Sirf Locations, Suppliers, Products aur Stock se hi stock ka risk nazar aane
  lagta hai.

Phir **bhari hui file humein bhej dein** (beacontwin.sales@gmail.com ya WhatsApp +92 304 8230266), hum muft import
kar denge. Ya khud import karein: har sheet ko CSV mein save karein aur **Data Management → Import** istemal karein.
Har import ya poora hota hai ya bilkul nahi: kisi row mein ghalti ho to kuch save nahi hota, aur har ghalti row ke
number ke saath dikhti hai.

## 4. Pehle nataij

BeaconTwin har raat sab kuch dobara hisaab karta hai: forecast, risk, kya order karna hai, aur alerts. Import ke
foran baad nataij dekhne hon to admin **Alerts** page par **Run the nightly job now** dabaye.

Aap ki company mein **recommended alert rules** pehle se lage hain: 7 din mein stock khatam, reorder point se
neeche, late purchase order, supplier ki reliability mein kami, demand mein achanak izafa, aur 30 din mein expiry.
Yeh **Alerts** page par aate hain. Email par chahiye hon to **Alerts → Rules** mein rule edit karein.

## 5. Roz ka kaam (10 minute)

1. **Overview**: kul risk, kitne products reorder karne hain, aur kahan kami hai.
2. **Alerts**: naye alerts dekhein. Jin par kaam ho raha hai unhein Acknowledge karein. Masla hal hone par yeh khud
   band ho jate hain.
3. **Replenishment**: kya, kitna aur kis se order karna hai. Mashwaron ko **Purchasing** mein purchase order mein
   badlein.
4. **Expiry Risk** (batch wale products): woh batches jo bikne se pehle expire ho jayenge, taake waqt par unhein
   doosri jagah bhej sakein ya discount de sakein.

Hafte mein ek dafa:

- **Supplier Risk**: kaun se supplier dheere ya ghair bharosemand hain, aur kahan aap sirf ek supplier par munhasir
  hain.
- **Forecast Accuracy**: forecast asal sales se kitna mila, taake pata ho kin numbers par bharosa karna hai.
- **Simulator / Scenarios**: "agar aisa ho to?" check karein, misaal: "hamara main supplier do hafte band rahe".
- **AI Analyst**: English mein sawal poochein, jaise "What should I reorder this week?" ya "Which products will run
  out first?".

## 6. Data taaza rakhein

Forecast utna hi achha hota hai jitni sales history. Nayi sales baqaidagi se upload karein (hafte mein ek dafa
kaafi hai), aur jab bhi stock ginein, stock upload kar dein. BeaconTwin mein purchase order receive karne se stock
khud update ho jata hai.

## Madad

WhatsApp +92 304 8230266 ya beacontwin.sales@gmail.com. Kuch ghalat lage to screenshot bhej dein.
