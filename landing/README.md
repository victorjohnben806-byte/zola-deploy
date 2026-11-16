# Zola landing page

A static site (HTML, CSS, JavaScript only), hosted free as a **Render Static Site**. Static sites on Render don't sleep and are served from a global CDN, so the page loads instantly even when the Zola app server is asleep. When someone opens the page, it quietly wakes the app so it's ready by the time they sign up or click "Open Zola".

## Deploy on Render
1. Push this `landing/` folder to your GitHub repo (it can sit next to the app code).
2. Render → **New → Static Site** → pick the repo and branch.
3. Settings:
   - **Root Directory**: leave empty
   - **Build Command**: `echo ok`
   - **Publish Directory**: `landing`
4. Create the site. You'll get an address like `https://zola-landing.onrender.com` (you can add your own domain later under Settings → Custom Domains).

## Connect it to the app
- Links and the sign-up form point to the address in `index.html`: `<body data-app-url="https://zola-deploy.onrender.com">`. Change it if your app moves (for example, to a new Frankfurt service).
- On the **app** service in Render, add:
  - `ZOLA_LANDING_ORIGINS` = your landing address, e.g. `https://zola-landing.onrender.com` (only this site may send sign-ups)
  - `ZOLA_ADMIN_EMAILS` = your email, so you get a notification for every sign-up

To see who has signed up, ask Zola in chat: "Who's on the waitlist?"

## Files
| File | What it is |
|---|---|
| `index.html` | The page |
| `styles.css` | All styling |
| `main.js` | Hero animation, scrolling timeline, voice demo, sign-up form |
| `og-image.png` | The picture shown when the link is shared on WhatsApp, X, LinkedIn, etc. |
| `zola-logo.svg` | Logo and browser tab icon |
