# UniCompute browser verification

A 1280 × 760 Chromium run exercised the public landing page, sign-up, sign-in,
verified session, VM request, clarification, revision, simulator approval,
saved history, instance lifecycle, and sign-out. The run used hosted Supabase
Auth on the separate test project and real disposable PostgreSQL. Model output
was deterministic and EC2 was simulated. The sign-up check did not send a
confirmation email; the test project's confirmation setting was restored.

The production build and 11 frontend tests passed. No production deployment,
live AWS, or live model behavior was verified. Small-screen layout was not
part of the recorded browser test.
