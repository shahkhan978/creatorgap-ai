# CreatorGap AI — GitHub Setup Guide (Roman Urdu)

Ye guide aapko batata hai ke CreatorGap AI ko GitHub par kese dalna hai, taake
app ke andar **Settings → Check for Updates** khud kaam kare. Poora kaam
lagbhag **10 minute** ka hai. Koi coding nahi — sirf click karna hai.

**Ahem warning (pehle parh lein):** GitHub repository **Public** hogi — matlab
duniya ka koi bhi shakhs usme jo kuch hoga wo dekh sakta hai. Is liye
**kabhi ye cheezein upload NA karein:**
- `LicenseAdmin/` folder (is mein aapki private key hai)
- `license_private_key.pem` ya `OWNER_LICENSE.txt`
- `server_config.json` (is mein aapka Meta App Secret hota hai)
- Koi `.db` file (is mein aapka data hota hai)

Is pack (`CreatorGapAI-GitHub`) mein in mein se **kuch bhi nahi hai** — ye pehle
se saaf hai. Bas neeche wale steps follow karein.

---

## Step 1 — GitHub account banayein (agar nahi hai)

1. Browser mein **github.com** kholein.
2. **Sign up** dabain, email + password + username likhein, **free plan** select karein.
3. Email par aane wala code dal kar account verify kar lein.

Agar account pehle se hai to seedha Step 2 par jain.

## Step 2 — Naya repository banayein

1. GitHub par upar right side **+** dabain → **New repository** select karein.
2. **Repository name:** `creatorgap-ai` likhein.
3. **Public** select karein (Private nahi — warna app update check nahi kar payegi).
4. **Add a README file** par tick **NA** lagayein (README hum pehle se de rahe hain).
5. **Add .gitignore** par bhi kuch select **NA** karein (humari `.gitignore` pehle se hai).
6. **Create repository** dabain.

## Step 3 — Is pack ki files repository mein upload karein

**Tareeqa A — Website se (asan, yehi use karein):**

1. Apne naye repository page par **Add file → Upload files** dabain.
2. Apne computer par `CreatorGapAI-GitHub` folder kholein.
3. Is folder ki **saari files aur folders** ko select kar ke browser wale page par **drag** kar dein — **lekin `CreatorGapAI-1.4.0.zip` ko NA kheenchein** (wo Step 4 mein Release mein jayegi, repository mein nahi).
4. Neeche **Commit changes** dabain.

**Tareeqa B — GitHub Desktop se (agar aapke computer par installed hai):**

1. GitHub Desktop kholein → **Clone a repository** → `creatorgap-ai` select karein.
2. `CreatorGapAI-GitHub` folder ki files (ZIP ke baghair) us cloned folder mein copy karein.
3. GitHub Desktop mein **Commit to main** → **Push origin** dabain.

## Step 4 — Release banayein aur ZIP upload karein (v1.4.0)

1. Repository page par right side **Releases** dabain → **Draft a new release**.
2. **Choose a tag** mein likhein: `v1.4.0` → **Create new tag** dabain.
3. **Release title** mein likhein: `CreatorGap AI v1.4.0`
4. Neeche **Attach binaries** wale box mein `CreatorGapAI-1.4.0.zip` file ko **drag** kar dein (yehi wo ZIP hai jo pack mein hai).
5. **Publish release** dabain.

## Step 5 — Manifest file theek karein aur uska Raw URL lein

**Pehle download_url badlein (bohat zaroori):**

1. Repository mein `creatorgap-manifest.json` file kholein.
2. Usme ye line hogi:
   `https://github.com/YOUR-USERNAME/creatorgap-ai/releases/download/v1.4.0/CreatorGapAI-1.4.0.zip`
3. Is mein **`YOUR-USERNAME` ki jagah apna asal GitHub username** likh dein.
   Misal: agar aapka username `sadiqkhan` hai to link ye banega:
   `https://github.com/sadiqkhan/creatorgap-ai/releases/download/v1.4.0/CreatorGapAI-1.4.0.zip`
4. File save kar dein (GitHub par file khol kar **pencil icon → Edit → Commit changes**).

**Ab Raw URL copy karein:**

5. `creatorgap-manifest.json` file khol kar **Raw** button dabain.
6. Upar address bar mein jo link ayega, use **copy** kar lein. Ye kuch is tarah hoga:
   `https://raw.githubusercontent.com/YOUR-USERNAME/creatorgap-ai/main/creatorgap-manifest.json`
   (Is mein bhi `YOUR-USERNAME` ki jagah aapka asal username hoga.)

## Step 6 — Apne software mein manifest URL lagayein

1. Apne computer par **CreatorGapAI** folder kholein (wo folder jahan `start.bat` hai).
2. `server_config.json` file Notepad mein kholein.
3. `"update_manifest_url":""` ki jagah Step 5 wala **Raw URL** likh dein. Misal:
   `"update_manifest_url":"https://raw.githubusercontent.com/sadiqkhan/creatorgap-ai/main/creatorgap-manifest.json"`
4. File **Save** kar dein.

## Step 7 — Test karein

1. Software chalayein (**start.bat**).
2. **Settings → Software Updates → Check for Updates** dabain.
3. Agar sab theek hai to likha ayega: **"You are on the latest version (1.4.0)"** — matlab update system kaam kar raha hai. ✅
4. Agar "not configured" likha aye to Step 6 dobara check karein (URL mein koi space ya ghalti to nahi).

## Step 8 — Students ki copies ke liye

Students ko di jane wali copy mein `server_config.json` mein **sirf** ye ek line honi chahiye — Meta App Secret kabhi nahi:

```json
{"update_manifest_url":"https://raw.githubusercontent.com/YOUR-USERNAME/creatorgap-ai/main/creatorgap-manifest.json"}
```

Is se har student ki copy aapke manifest se update check karegi, aur aapke secrets un tak kabhi nahi pahunchenge.

---

## Agli dafa naya version kese publish karein (har update par yehi 3 kaam)

1. **Release:** GitHub par nayi Release banayein (Step 4 jesa) — naya tag (jesa `v1.4.1`) + nayi ZIP upload karein.
2. **Manifest:** `creatorgap-manifest.json` mein `version`, `download_url` aur `sha256` (nayi ZIP ka hash) badal dein — har nayi ZIP ka SHA-256 main aapko bhej dunga.
3. **Test:** Apni copy mein **Check for Updates** dabain — naya version dikhna chahiye, phir **Download & Install** dabain.

---

## Agar kuch ghalat ho jaye

- **"404 Not Found"** update check par: ya to repository **Private** hai (Public karein), ya manifest ka Raw URL ghalat hai (Step 5 dobara karein).
- **"Checksum mismatch"**: Release mein ghalat ZIP upload hui hai — sahi ZIP dobara upload karein aur manifest ka `sha256` check karein.
- **Repository mein ghalti se secret file upload ho gayi**: foran GitHub par us file ko delete karein (**file khol kar ... → Delete file**), aur agar private key upload hui ho to turant batayein — key badalni paregi.
