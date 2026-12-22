# Put the Mumbai & Thane Toilet Finder online (GitHub → Render → Cloudflare Pages)

No terminal needed: everything below happens in your web browser. It takes about 30 minutes the first time.

How the pieces fit:

```
Phone ──HTTPS──> Cloudflare Pages (the app: web/ folder)
                    │  /api/* is forwarded to
                    ▼
                 Render (Python API, free)  ──>  Neon (Postgres + PostGIS database, free)
```

You need free accounts on GitHub, Neon, Render and Cloudflare. Sign up for Neon and Render with **"Continue with GitHub"**, which saves you from making more passwords. Cloudflare needs an email and password.

Netlify also works for the app (`netlify.toml` is still in the repo), but its free plan can pause deploys when credits run out. Cloudflare Pages has no such limit, so this guide uses it.

---

## Step 1: Code on GitHub

The code must be in a GitHub repository, e.g. `thane-toilet-locator`. It can stay **private**, because Cloudflare and Render can read private repos once you sign in with GitHub.

## Step 2: Database on Neon (5 min)

1. Go to https://neon.tech, then **Sign up** → **Continue with GitHub**.
2. Create a project: name it `thane-toilets`, pick region **AWS Asia Pacific (Singapore)**, and leave everything else as it is.
3. On the project dashboard, click **Connect**. Copy the **connection string**. It looks like
   `postgresql://neondb_owner:xxxx@ep-something.ap-southeast-1.aws.neon.tech/neondb?sslmode=require`
4. Keep it in Notepad for Step 3. Treat it like a password.

You don't need to create any tables. The API creates them, including PostGIS, the first time it starts.

## Step 3: API on Render (10 min)

1. Go to https://render.com, then **Get Started** → **GitHub**, and allow access to your repo.
2. In the dashboard click **New +** → **Blueprint**.
3. Pick the `thane-toilet-locator` repo. Render reads `render.yaml` and shows a service called **thane-toilets-api**.
4. It asks for **DATABASE_URL**: paste the Neon connection string from Step 2.
5. Click **Apply**. The first build takes 3–5 minutes. Wait until the service shows **Live**.
6. Click the service and copy its URL at the top, e.g. `https://thane-toilets-api.onrender.com`. Your name may have extra letters.
7. Check it works: open `<your URL>/api/health` in the browser. You should see something like `{"ok":true,"toilets":8,...}`.

## Step 4: App on Cloudflare Pages (10 min)

1. Go to https://dash.cloudflare.com/sign-up and create a free account (email + password), then confirm the email.
2. In the left menu click **Workers & Pages** (on some screens it's under **Compute**).
3. Click **Create application**. Scroll to the bottom and click **Get started** next to "Looking to deploy Pages?" (it may say **Continue to Pages** or show a **Pages** tab instead).
4. Click **Import an existing Git repository** → **GitHub** → **Connect GitHub**. In the GitHub window, sign in as `rahul-akhade21`, choose **Only select repositories** → `thane-toilet-locator` → **Install & Authorize**.
5. Back in Cloudflare, pick `thane-toilet-locator` and click **Begin setup**.
6. Fill in the build settings:
   * **Project name:** e.g. `mumbai-thane-toilets`. This becomes `https://mumbai-thane-toilets.pages.dev`.
   * **Production branch:** `main`
   * **Framework preset:** `None`
   * **Build command:** leave empty
   * **Build output directory:** `web`
7. Open **Environment variables (advanced)** → **Add variable**:
   * Variable name: `API_ORIGIN`
   * Value: your Render URL from Step 3, e.g. `https://thane-toilets-api.onrender.com`, with nothing after `.com`
8. Click **Save and Deploy**. In 1–2 minutes it says **Success**. Click **Continue to project**, then open the `….pages.dev` link.
9. Check the connection: open `https://<your-project>.pages.dev/api/health`. You should see `{"ok":true,"toilets":…}`. If the API was asleep, wait a minute and refresh.
10. Open the site on your phone and allow location. Cloudflare gives HTTPS automatically, and phone GPS only works over HTTPS.

If you forgot the variable in step 7: go to the project → **Settings** → **Variables and Secrets** → **Add** → `API_ORIGIN`, then **Deployments** → the latest one → **⋯** → **Retry deployment**. Variables only apply to new deployments.

Optional: in the project → **Custom domains** → **Set up a custom domain** you can use your own domain, e.g. `toilets.rahulakhade.com`.

From now on every change pushed to GitHub redeploys the site by itself within a minute or two.

**Cloudflare made a "Worker" instead of a Pages project?** (You'll see *Version ID* and *Edit code* on its page.) That works too. The repo's `wrangler.jsonc` sets everything, including `API_ORIGIN`, so skip the variable in the dashboard. If your Render address isn't `https://thane-toilets-api.onrender.com`, edit that line in `wrangler.jsonc` on GitHub and commit; Cloudflare redeploys by itself. The site address is `https://thane-toilet-locator.<your-subdomain>.workers.dev` (shown on the Worker's **Overview** page).

**Already on Netlify?** The old Netlify site keeps working with its last version. Once the Cloudflare site works, you can leave Netlify as it is or delete the site there (**Site configuration** → **Delete this site**). If you ever go back to Netlify, the only setting is the Render URL in `netlify.toml`.

## Step 5: Refresh the OpenStreetMap toilets (3 min)

The repo already includes the BMC (Mumbai) toilets and the Thane Smart City restrooms. To add or update every toilet mapped in OpenStreetMap:

1. On GitHub, open your repo → **Actions** tab. If asked, click **I understand my workflows, go ahead and enable them**.
2. Click **Refresh toilet data** on the left → **Run workflow** → **Run workflow**.
3. After about a minute it turns green and commits the new data. Render redeploys automatically (3–5 min) and loads it.

This also runs by itself on the 1st of every month.

---

## Everyday changes (all on GitHub, no terminal)

* **Fix a Smart City pin / add a toilet:** edit `data/smart_city/thane_smart_city_restrooms.csv` on GitHub (pencil icon). Put the phone-GPS `lat,lng` taken at the entrance, set `coord_status` to `surveyed`, and fill `verified_by` and `verified_on`. Commit; the data refresh runs by itself and merges it.
* **Change the app's look or text:** edit files in `web/`. Cloudflare Pages redeploys within a minute or two of each commit.
* **Hide a spam review:** in Neon, open **SQL Editor** and run `UPDATE toilet_reviews SET is_hidden = true WHERE id = 123;`

* **Update the BMC (Mumbai) toilets:** download a newer KML from https://data.opencity.in/dataset/mumbai-public-toilets-map. On GitHub, open `data/opencity/raw`, delete the old `.kml`, then **Add file** → **Upload files** with the new one and commit. The data refresh runs by itself.

## Good to know

* **Render's free plan sleeps** after 15 minutes without visitors. The first person after that waits about 50 seconds while it wakes up. Render's Starter plan (about $7/month) stays awake. Alternatively, a free uptime monitor (e.g. UptimeRobot) can ping `<your Render URL>/api/health` every 10 minutes.
* **Map tiles:** the default OpenStreetMap tile server is fine for a small launch but not for heavy traffic (see README, "Map tiles").
* **Costs:** Neon, Render (free plan) and Cloudflare Pages (free plan) are all free at small scale.
* **If the app says "Couldn't load toilets":** open `https://<your-project>.pages.dev/api/health`. If it says the server is waking up, wait a minute. If it keeps failing, check `API_ORIGIN` (Step 4, item 7) matches your Render URL, then retry the latest deployment.
