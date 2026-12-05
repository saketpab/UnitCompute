# UniCompute account pages

A frontend preview for the public landing page, sign-in, and sign-up. The dashboard
screenshot informed the navy, gold, and cool gray palette only. It was not recreated.

The sign-in and sign-up forms validate in the browser and show preview feedback.
They do not send or save credentials. Attach the FastAPI auth endpoints in a separate
integration; do not put the database URL or password in the frontend.

```sh
npm ci
npm run dev
npm run build
node --test tests/routes.test.mjs
npm run test:sites
```
