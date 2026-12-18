# Put Thane Toilet Finder online (GitHub → Render → Netlify)

No terminal needed: everything below happens in your web browser. It takes about 30 minutes the first time.

How the pieces fit:

```
Phone ──HTTPS──> Netlify (the app: web/ folder)
                    │  /api/* is forwarded to
                    ▼
                 Render (Python API, free)  ──>  Neon (Postgres + PostGIS database, free)
```

You need free accounts on GitHub, Neon, Render and Netlify. Sign up for the last three with **"Continue with GitHub"**, which saves you from making more passwords.

---

## Step 1: Code on GitHub

The code must be in a GitHub repository, e.g. `thane-toilet-locator`. It can stay **private**, because Netlify and Render can read private repos once you sign in with GitHub.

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

## Step 4: Point the app at your API (2 min)

1. On GitHub, open your repo and click the file **netlify.toml**.
2. Click the ✏️ pencil icon (Edit).
3. Find the line `to = "https://thane-toilets-api.onrender.com/api/:splat"`. Replace only the `https://…onrender.com` part with **your** Render URL from Step 3, keeping `/api/:splat` on the end.
4. Click **Commit changes…** → **Commit changes**.

If your Render URL is exactly `https://thane-toilets-api.onrender.com`, you can skip this step.

## Step 5: App on Netlify (5 min)

1. Go to https://app.netlify.com, then **Sign up** → **GitHub**.
2. Click **Add new site** → **Import an existing project** → **GitHub**, and pick the repo. If it isn't listed, click "Configure the Netlify app on GitHub" and give it access to that repo.
3. Netlify reads `netlify.toml`, so the publish directory is already `web`. Leave the build command empty and click **Deploy**.
4. In about a minute you get an address like `https://random-name-123.netlify.app`. To change it, go to **Site configuration** → **Change site name**, e.g. `thane-toilets` → `https://thane-toilets.netlify.app`.
5. Open it on your phone and allow location. Netlify gives HTTPS automatically, and phone GPS only works over HTTPS.

Optional: under **Domain management** you can add your own domain (e.g. `toilets.technogeekz.com`).

## Step 6: Load the real OpenStreetMap toilets (3 min)

At first the app only has the 8 Smart City restrooms (with approximate pins). To add every toilet mapped in OpenStreetMap:

1. On GitHub, open your repo → **Actions** tab. If asked, click **I understand my workflows, go ahead and enable them**.
2. Click **Refresh toilet data** on the left → **Run workflow** → **Run workflow**.
3. After about a minute it turns green and commits the new data. Render redeploys automatically (3–5 min) and loads it.

This also runs by itself on the 1st of every month.

---

## Everyday changes (all on GitHub, no terminal)

* **Fix a Smart City pin / add a toilet:** edit `data/smart_city/thane_smart_city_restrooms.csv` on GitHub (pencil icon). Put the phone-GPS `lat,lng` taken at the entrance, set `coord_status` to `surveyed`, and fill `verified_by` and `verified_on`. Commit, then run **Refresh toilet data** (Step 6) so it is merged.
* **Change the app's look or text:** edit files in `web/`. Netlify redeploys within a minute of each commit.
* **Hide a spam review:** in Neon, open **SQL Editor** and run `UPDATE toilet_reviews SET is_hidden = true WHERE id = 123;`

* **Add the BMC (Mumbai) toilets near the Mulund border:** open https://data.opencity.in/dataset/mumbai-public-toilets-map, click **Download** to get the KML file. On GitHub, go to the `data/opencity/raw` folder (or create it), then **Add file** → **Upload files**, drop the KML and commit. The data refresh then runs by itself and keeps only the points inside the Thane area.

## Good to know

* **Render's free plan sleeps** after 15 minutes without visitors. The first person after that waits about 50 seconds while it wakes up. Render's Starter plan (about $7/month) stays awake. Alternatively, a free uptime monitor (e.g. UptimeRobot) can ping `<your Render URL>/api/health` every 10 minutes.
* **Map tiles:** the default OpenStreetMap tile server is fine for a small launch but not for heavy traffic (see README, "Map tiles").
* **Costs:** Neon, Render (free plan) and Netlify (free plan) are all free at small scale.
* **If the app says "Couldn't load toilets":** open `https://<your-site>.netlify.app/api/health`. If that fails, the URL in `netlify.toml` (Step 4) is wrong, or Render is still waking up.
