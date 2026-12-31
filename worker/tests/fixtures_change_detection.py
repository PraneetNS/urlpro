"""36 realistic before/after HTML fixtures for Phase 3 change detection."""
# ruff: noqa: E501

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ChangeFixture:
    name: str
    category: str  # price | date | negation | removed_clause | title | noise
    expect_flagged: bool
    expected_kinds: frozenset[str]
    before_html: str
    after_html: str


def _page(title: str, body: str, *, head_extra: str = "") -> str:
    return (
        f"<!doctype html><html><head><title>{title}</title>{head_extra}</head>"
        f"<body><nav><a href='/'>Home</a> <a href='/help'>Help</a></nav>"
        f"{body}<footer>Copyright 2026 Example Inc.</footer></body></html>"
    )


FIXTURES: tuple[ChangeFixture, ...] = (
    # --- PRICE FIXTURES (8, including 4 product pages with prices outside article body) ---
    ChangeFixture(
        name="price_usd_subscription",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=_page(
            "Cloud Storage Pricing",
            "<main><article><h1>Cloud Storage Pricing</h1>"
            "<p>Our Pro plan includes 2 TB of encrypted cloud storage and version history for all your devices.</p>"
            "<p>Pro plan subscription costs $19.99 per month billed monthly.</p></article></main>",
        ),
        after_html=_page(
            "Cloud Storage Pricing",
            "<main><article><h1>Cloud Storage Pricing</h1>"
            "<p>Our Pro plan includes 2 TB of encrypted cloud storage and version history for all your devices.</p>"
            "<p>Pro plan subscription costs $24.99 per month billed monthly.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="price_inr_indian_grouping",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=_page(
            "Electric Scooter Ex-Showroom Price",
            "<main><article><h1>Electric Scooter S1 Pro</h1>"
            "<p>The scooter delivers a certified range of 195 km on a single charge with fast home charging.</p>"
            "<p>Ex-showroom price in Bengaluru is ₹1,25,000 including standard charger.</p></article></main>",
        ),
        after_html=_page(
            "Electric Scooter Ex-Showroom Price",
            "<main><article><h1>Electric Scooter S1 Pro</h1>"
            "<p>The scooter delivers a certified range of 195 km on a single charge with fast home charging.</p>"
            "<p>Ex-showroom price in Bengaluru is ₹1,42,500 including standard charger.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="price_rs_phone_in_main",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=_page(
            "Smartphone Store",
            "<main><h1>Phone X</h1>"
            "<p>A good phone with a long description of its many features, bright display, and all-day battery life.</p>"
            "<div class='price'>Rs 49,999</div></main>",
        ),
        after_html=_page(
            "Smartphone Store",
            "<main><h1>Phone X</h1>"
            "<p>A good phone with a long description of its many features, bright display, and all-day battery life.</p>"
            "<div class='price'>Rs 54,999</div></main>",
        ),
    ),
    ChangeFixture(
        name="price_eur_discount_pct",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=_page(
            "Annual Pass Offer",
            "<main><article><h1>Annual Museum Pass</h1>"
            "<p>Unlimited entry to twelve participating national museums across the city for a full year.</p>"
            "<p>Standard pass is €99 with a 20% student discount available at checkout.</p></article></main>",
        ),
        after_html=_page(
            "Annual Pass Offer",
            "<main><article><h1>Annual Museum Pass</h1>"
            "<p>Unlimited entry to twelve participating national museums across the city for a full year.</p>"
            "<p>Standard pass is €119 with a 10% student discount available at checkout.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="price_product_sidebar_outside_article",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=_page(
            "Ultrabook 14 Product Page",
            "<div class='layout'>"
            "<article><h1>Ultrabook 14</h1>"
            "<p>Engineered with an aluminum chassis, matte anti-glare screen, and silent thermal cooling for long workdays.</p>"
            "<p>Includes two Thunderbolt ports, full-size HDMI, and a backlit keyboard built for heavy typing.</p></article>"
            "<aside class='buy-box'><div class='product-price'>₹84,990</div><button>Add to cart</button></aside>"
            "</div>",
        ),
        after_html=_page(
            "Ultrabook 14 Product Page",
            "<div class='layout'>"
            "<article><h1>Ultrabook 14</h1>"
            "<p>Engineered with an aluminum chassis, matte anti-glare screen, and silent thermal cooling for long workdays.</p>"
            "<p>Includes two Thunderbolt ports, full-size HDMI, and a backlit keyboard built for heavy typing.</p></article>"
            "<aside class='buy-box'><div class='product-price'>₹92,490</div><button>Add to cart</button></aside>"
            "</div>",
        ),
    ),
    ChangeFixture(
        name="price_product_itemprop_outside_article",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=_page(
            "Noise Cancelling Headphones",
            "<header><span itemprop='price' content='₹29,990'>₹29,990</span></header>"
            "<article><h1>Studio ANC Headphones</h1>"
            "<p>Adaptive acoustic cancellation blocks cabin rumble while preserving clear vocal detail during calls.</p>"
            "<p>Memory foam ear cushions provide thirty hours of comfortable wireless listening.</p></article>",
        ),
        after_html=_page(
            "Noise Cancelling Headphones",
            "<header><span itemprop='price' content='₹34,990'>₹34,990</span></header>"
            "<article><h1>Studio ANC Headphones</h1>"
            "<p>Adaptive acoustic cancellation blocks cabin rumble while preserving clear vocal detail during calls.</p>"
            "<p>Memory foam ear cushions provide thirty hours of comfortable wireless listening.</p></article>",
        ),
    ),
    ChangeFixture(
        name="price_product_meta_tag_outside_article",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=_page(
            "Standing Desk Pro",
            "<article><h1>Standing Desk Pro</h1>"
            "<p>Dual-motor steel frame adjusts smoothly between sitting and standing heights with four memory presets.</p>"
            "<p>Solid oak desktop resists scratches and supports heavy multi-monitor workstation setups.</p></article>",
            head_extra=(
                "<meta property='product:price:amount' content='399.00'>"
                "<meta property='product:price:currency' content='USD'>"
            ),
        ),
        after_html=_page(
            "Standing Desk Pro",
            "<article><h1>Standing Desk Pro</h1>"
            "<p>Dual-motor steel frame adjusts smoothly between sitting and standing heights with four memory presets.</p>"
            "<p>Solid oak desktop resists scratches and supports heavy multi-monitor workstation setups.</p></article>",
            head_extra=(
                "<meta property='product:price:amount' content='479.00'>"
                "<meta property='product:price:currency' content='USD'>"
            ),
        ),
    ),
    ChangeFixture(
        name="price_product_jsonld_outside_article",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=_page(
            "Mirrorless Camera Kit",
            "<article><h1>Mirrorless Camera Kit</h1>"
            "<p>Full-frame sensor captures crisp low-light photographs and stabilized 4K video for documentary work.</p>"
            "<p>Weather-sealed magnesium body pairs with the compact 28-70mm zoom lens included in the box.</p></article>",
            head_extra=(
                '<script type="application/ld+json">'
                '{"@type":"Product","name":"Mirrorless Camera Kit",'
                '"offers":{"@type":"Offer","price":"1,49,990","priceCurrency":"INR"}}'
                "</script>"
            ),
        ),
        after_html=_page(
            "Mirrorless Camera Kit",
            "<article><h1>Mirrorless Camera Kit</h1>"
            "<p>Full-frame sensor captures crisp low-light photographs and stabilized 4K video for documentary work.</p>"
            "<p>Weather-sealed magnesium body pairs with the compact 28-70mm zoom lens included in the box.</p></article>",
            head_extra=(
                '<script type="application/ld+json">'
                '{"@type":"Product","name":"Mirrorless Camera Kit",'
                '"offers":{"@type":"Offer","price":"1,64,990","priceCurrency":"INR"}}'
                "</script>"
            ),
        ),
    ),
    # --- DATE FIXTURES (6) ---
    ChangeFixture(
        name="date_iso_deadline",
        category="date",
        expect_flagged=True,
        expected_kinds=frozenset({"date"}),
        before_html=_page(
            "Grant Application Portal",
            "<main><article><h1>Community Research Grant</h1>"
            "<p>Independent researchers and civic laboratories may submit proposals for open data infrastructure.</p>"
            "<p>Final submission deadline is 2026-03-31 at midnight UTC.</p></article></main>",
        ),
        after_html=_page(
            "Grant Application Portal",
            "<main><article><h1>Community Research Grant</h1>"
            "<p>Independent researchers and civic laboratories may submit proposals for open data infrastructure.</p>"
            "<p>Final submission deadline is 2026-02-15 at midnight UTC.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="date_named_month_effective",
        category="date",
        expect_flagged=True,
        expected_kinds=frozenset({"date"}),
        before_html=_page(
            "API Deprecation Notice",
            "<main><article><h1>Legacy v1 API Retirement</h1>"
            "<p>Developers using the legacy webhook format should migrate to signed v2 payloads.</p>"
            "<p>Legacy endpoints will be shut down on January 15, 2026.</p></article></main>",
        ),
        after_html=_page(
            "API Deprecation Notice",
            "<main><article><h1>Legacy v1 API Retirement</h1>"
            "<p>Developers using the legacy webhook format should migrate to signed v2 payloads.</p>"
            "<p>Legacy endpoints will be shut down on March 1, 2026.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="date_indian_dmy_format",
        category="date",
        expect_flagged=True,
        expected_kinds=frozenset({"date"}),
        before_html=_page(
            "Exam Schedule Circular",
            "<main><article><h1>Entrance Examination Schedule</h1>"
            "<p>Candidates must download their hall tickets from the official portal before reporting to the center.</p>"
            "<p>Last date for fee payment is 15/06/2026 without late penalty.</p></article></main>",
        ),
        after_html=_page(
            "Exam Schedule Circular",
            "<main><article><h1>Entrance Examination Schedule</h1>"
            "<p>Candidates must download their hall tickets from the official portal before reporting to the center.</p>"
            "<p>Last date for fee payment is 30/06/2026 without late penalty.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="date_event_rescheduled",
        category="date",
        expect_flagged=True,
        expected_kinds=frozenset({"date"}),
        before_html=_page(
            "Annual Developer Summit",
            "<main><article><h1>Developer Summit</h1>"
            "<p>Join engineers and maintainers for two days of hands-on workshops and architecture reviews.</p>"
            "<p>The keynote opens on 12 October 2026 in the main auditorium.</p></article></main>",
        ),
        after_html=_page(
            "Annual Developer Summit",
            "<main><article><h1>Developer Summit</h1>"
            "<p>Join engineers and maintainers for two days of hands-on workshops and architecture reviews.</p>"
            "<p>The keynote opens on 19 October 2026 in the main auditorium.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="date_fiscal_quarter",
        category="date",
        expect_flagged=True,
        expected_kinds=frozenset({"date"}),
        before_html=_page(
            "Product Roadmap",
            "<main><article><h1>Hardware Release Roadmap</h1>"
            "<p>Self-hosted enterprise audit logs and hardware security key support are in active development.</p>"
            "<p>General availability is scheduled for Q2 2026 across all regions.</p></article></main>",
        ),
        after_html=_page(
            "Product Roadmap",
            "<main><article><h1>Hardware Release Roadmap</h1>"
            "<p>Self-hosted enterprise audit logs and hardware security key support are in active development.</p>"
            "<p>General availability is scheduled for Q4 2026 across all regions.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="date_warranty_expiry",
        category="date",
        expect_flagged=True,
        expected_kinds=frozenset({"date"}),
        before_html=_page(
            "Battery Replacement Program",
            "<main><article><h1>Extended Battery Program</h1>"
            "<p>Affected devices manufactured in the initial batch qualify for a free battery swap at service centers.</p>"
            "<p>Coverage remains valid through 31 Dec 2026 for registered serial numbers.</p></article></main>",
        ),
        after_html=_page(
            "Battery Replacement Program",
            "<main><article><h1>Extended Battery Program</h1>"
            "<p>Affected devices manufactured in the initial batch qualify for a free battery swap at service centers.</p>"
            "<p>Coverage remains valid through 30 Jun 2026 for registered serial numbers.</p></article></main>",
        ),
    ),
    # --- NEGATION FIXTURES (6) ---
    ChangeFixture(
        name="negation_refund_reversed",
        category="negation",
        expect_flagged=True,
        expected_kinds=frozenset({"negation"}),
        before_html=_page(
            "Billing Policy",
            "<main><article><h1>Subscription Billing Policy</h1>"
            "<p>We aim to keep subscription billing transparent for teams of every size.</p>"
            "<p>Annual subscriptions are refundable within thirty days of purchase.</p></article></main>",
        ),
        after_html=_page(
            "Billing Policy",
            "<main><article><h1>Subscription Billing Policy</h1>"
            "<p>We aim to keep subscription billing transparent for teams of every size.</p>"
            "<p>Annual subscriptions are not refundable within thirty days of purchase.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="negation_free_shipping_removed",
        category="negation",
        expect_flagged=True,
        expected_kinds=frozenset({"negation"}),
        before_html=_page(
            "Shipping Information",
            "<main><article><h1>International Delivery</h1>"
            "<p>Packages are dispatched from our central warehouse with tracked courier service.</p>"
            "<p>Standard orders include free international shipping to supported destinations.</p></article></main>",
        ),
        after_html=_page(
            "Shipping Information",
            "<main><article><h1>International Delivery</h1>"
            "<p>Packages are dispatched from our central warehouse with tracked courier service.</p>"
            "<p>Standard orders do not include free international shipping to supported destinations.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="negation_no_longer_allowed",
        category="negation",
        expect_flagged=True,
        expected_kinds=frozenset({"negation"}),
        before_html=_page(
            "License Terms",
            "<main><article><h1>Commercial License</h1>"
            "<p>This agreement governs use of the software toolkit by commercial organizations.</p>"
            "<p>Redistribution of compiled binaries is allowed for client projects.</p></article></main>",
        ),
        after_html=_page(
            "License Terms",
            "<main><article><h1>Commercial License</h1>"
            "<p>This agreement governs use of the software toolkit by commercial organizations.</p>"
            "<p>Redistribution of compiled binaries is no longer allowed for client projects.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="negation_privacy_never_removed",
        category="negation",
        expect_flagged=True,
        expected_kinds=frozenset({"negation"}),
        before_html=_page(
            "Privacy Commitment",
            "<main><article><h1>Data Privacy</h1>"
            "<p>Account contact details are collected solely to operate authentication and security alerts.</p>"
            "<p>We never sell customer email addresses to advertising brokers.</p></article></main>",
        ),
        after_html=_page(
            "Privacy Commitment",
            "<main><article><h1>Data Privacy</h1>"
            "<p>Account contact details are collected solely to operate authentication and security alerts.</p>"
            "<p>We sell customer email addresses to advertising brokers.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="negation_cannot_cancel",
        category="negation",
        expect_flagged=True,
        expected_kinds=frozenset({"negation"}),
        before_html=_page(
            "Membership FAQ",
            "<main><article><h1>Managing Your Membership</h1>"
            "<p>Members can review invoices and update payment methods inside account settings.</p>"
            "<p>Members can cancel their contract online at any time.</p></article></main>",
        ),
        after_html=_page(
            "Membership FAQ",
            "<main><article><h1>Managing Your Membership</h1>"
            "<p>Members can review invoices and update payment methods inside account settings.</p>"
            "<p>Members cannot cancel their contract online at any time.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="negation_non_refundable_clause",
        category="negation",
        expect_flagged=True,
        expected_kinds=frozenset({"negation"}),
        before_html=_page(
            "Booking Conditions",
            "<main><article><h1>Hotel Booking Conditions</h1>"
            "<p>Check-in opens at noon local time and requires valid government identification.</p>"
            "<p>Reservation deposits are refundable upon written notice before arrival.</p></article></main>",
        ),
        after_html=_page(
            "Booking Conditions",
            "<main><article><h1>Hotel Booking Conditions</h1>"
            "<p>Check-in opens at noon local time and requires valid government identification.</p>"
            "<p>Reservation deposits are non-refundable upon written notice before arrival.</p></article></main>",
        ),
    ),
    # --- REMOVED CLAUSE FIXTURES (4) ---
    ChangeFixture(
        name="removed_liability_clause",
        category="removed_clause",
        expect_flagged=True,
        expected_kinds=frozenset({"removed"}),
        before_html=_page(
            "Terms of Service",
            "<main><article><h1>Terms of Service</h1>"
            "<p>By accessing the platform you agree to comply with applicable laws and acceptable use rules.</p>"
            "<p>We provide direct liability indemnification for third-party intellectual property claims against enterprise customers.</p>"
            "<p>Disputes will be resolved through binding arbitration in the jurisdiction of incorporation.</p></article></main>",
        ),
        after_html=_page(
            "Terms of Service",
            "<main><article><h1>Terms of Service</h1>"
            "<p>By accessing the platform you agree to comply with applicable laws and acceptable use rules.</p>"
            "<p>Disputes will be resolved through binding arbitration in the jurisdiction of incorporation.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="removed_data_deletion_guarantee",
        category="removed_clause",
        expect_flagged=True,
        expected_kinds=frozenset({"removed"}),
        before_html=_page(
            "Privacy Policy",
            "<main><article><h1>Privacy Policy</h1>"
            "<p>We collect diagnostic logs to keep servers reliable and detect abusive traffic.</p>"
            "<p>Upon account closure, all personal records and backups are permanently purged within thirty days.</p>"
            "<p>You may contact our privacy officer with questions about stored records.</p></article></main>",
        ),
        after_html=_page(
            "Privacy Policy",
            "<main><article><h1>Privacy Policy</h1>"
            "<p>We collect diagnostic logs to keep servers reliable and detect abusive traffic.</p>"
            "<p>You may contact our privacy officer with questions about stored records.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="removed_sla_credit_clause",
        category="removed_clause",
        expect_flagged=True,
        expected_kinds=frozenset({"removed"}),
        before_html=_page(
            "Service Level Agreement",
            "<main><article><h1>Service Level Agreement</h1>"
            "<p>Our infrastructure operates across multiple availability zones with automated failover.</p>"
            "<p>If monthly uptime drops below ninety-nine point nine percent, customers automatically receive a twenty percent invoice credit.</p>"
            "<p>Scheduled maintenance windows are announced in advance on the status page.</p></article></main>",
        ),
        after_html=_page(
            "Service Level Agreement",
            "<main><article><h1>Service Level Agreement</h1>"
            "<p>Our infrastructure operates across multiple availability zones with automated failover.</p>"
            "<p>Scheduled maintenance windows are announced in advance on the status page.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="removed_free_tier_paragraph",
        category="removed_clause",
        expect_flagged=True,
        expected_kinds=frozenset({"removed"}),
        before_html=_page(
            "Platform Plans",
            "<main><article><h1>Platform Plans</h1>"
            "<p>Choose the plan that fits your team's deployment scale and security requirements.</p>"
            "<p>The Free Hobby tier remains available forever for personal open-source projects with no credit card required.</p>"
            "<p>Enterprise plans include dedicated support engineers and custom retention policies.</p></article></main>",
        ),
        after_html=_page(
            "Platform Plans",
            "<main><article><h1>Platform Plans</h1>"
            "<p>Choose the plan that fits your team's deployment scale and security requirements.</p>"
            "<p>Enterprise plans include dedicated support engineers and custom retention policies.</p></article></main>",
        ),
    ),
    # --- TITLE EDIT FIXTURES (4) ---
    ChangeFixture(
        name="title_only_edit",
        category="title",
        expect_flagged=True,
        expected_kinds=frozenset({"title"}),
        before_html=_page(
            "Beta Terms of Service",
            "<main><article><p>These terms govern access to the service and all connected integrations.</p>"
            "<p>Accounts must maintain accurate contact details for security notifications.</p></article></main>",
        ),
        after_html=_page(
            "Final Binding Terms of Service",
            "<main><article><p>These terms govern access to the service and all connected integrations.</p>"
            "<p>Accounts must maintain accurate contact details for security notifications.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="title_price_edit",
        category="title",
        expect_flagged=True,
        expected_kinds=frozenset({"title"}),
        before_html=_page(
            "Pro Plan - $15/mo",
            "<main><article><p>Includes unlimited repositories, automated builds, and team role management.</p></article></main>",
        ),
        after_html=_page(
            "Pro Plan - $25/mo",
            "<main><article><p>Includes unlimited repositories, automated builds, and team role management.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="title_negation_edit",
        category="title",
        expect_flagged=True,
        expected_kinds=frozenset({"title"}),
        before_html=_page(
            "Refund Policy: Eligible Plans",
            "<main><article><p>Contact customer support with your order receipt for assistance.</p></article></main>",
        ),
        after_html=_page(
            "Refund Policy: Non-Refundable Plans",
            "<main><article><p>Contact customer support with your order receipt for assistance.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="title_and_body_edit",
        category="title",
        expect_flagged=True,
        expected_kinds=frozenset({"title", "edited"}),
        before_html=_page(
            "Open Source License Guide",
            "<main><article><p>Our core library is distributed under a permissive open-source license for community contributors.</p></article></main>",
        ),
        after_html=_page(
            "Source-Available License Guide",
            "<main><article><p>Our core library is distributed under a restricted commercial source-available license for enterprise evaluation.</p></article></main>",
        ),
    ),
    # --- NOISE FIXTURES (8 — MUST NOT BE FLAGGED) ---
    ChangeFixture(
        name="noise_rotating_ad_banner",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=_page(
            "City Transit Report",
            "<div class='ad-banner'>Advertisement</div>"
            "<main><article><h1>City Transit Report</h1>"
            "<p>Commuter rail ridership grew steadily across all suburban corridors this quarter.</p>"
            "<p>New electric buses will enter service on downtown routes next spring.</p></article></main>"
            "<aside class='ads'><p>Sponsored</p></aside>",
        ),
        after_html=_page(
            "City Transit Report",
            "<div class='ad-banner'>Sponsored content</div>"
            "<main><article><h1>City Transit Report</h1>"
            "<p>Commuter rail ridership grew steadily across all suburban corridors this quarter.</p>"
            "<p>New electric buses will enter service on downtown routes next spring.</p></article></main>"
            "<aside class='ads'><p>Advertisement</p></aside>",
        ),
    ),
    ChangeFixture(
        name="noise_view_counter",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=_page(
            "Engineering Postmortem",
            "<main><article><h1>Database Failover Postmortem</h1>"
            "<p>12,345 views</p>"
            "<p>A misconfigured connection pool caused elevated latency during peak traffic hours.</p>"
            "<p>We added automated pool health checks and stricter circuit breakers to prevent recurrence.</p></article></main>",
        ),
        after_html=_page(
            "Engineering Postmortem",
            "<main><article><h1>Database Failover Postmortem</h1>"
            "<p>12,891 views</p>"
            "<p>A misconfigured connection pool caused elevated latency during peak traffic hours.</p>"
            "<p>We added automated pool health checks and stricter circuit breakers to prevent recurrence.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="noise_updated_minutes_ago",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=_page(
            "Weather Advisory",
            "<main><article><h1>Coastal Rainfall Advisory</h1>"
            "<p>Updated 5 minutes ago</p>"
            "<p>Heavy showers are forecast along the coastal belt through late evening.</p>"
            "<p>Residents in low-lying neighborhoods should monitor municipal alerts.</p></article></main>",
        ),
        after_html=_page(
            "Weather Advisory",
            "<main><article><h1>Coastal Rainfall Advisory</h1>"
            "<p>Updated 14 minutes ago</p>"
            "<p>Heavy showers are forecast along the coastal belt through late evening.</p>"
            "<p>Residents in low-lying neighborhoods should monitor municipal alerts.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="noise_published_hours_ago",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=_page(
            "Local Sports Recap",
            "<main><article><h1>Weekend Marathon Results</h1>"
            "<p>Published 2 hours ago</p>"
            "<p>Over eight thousand runners completed the scenic riverfront marathon course under clear skies.</p></article></main>",
        ),
        after_html=_page(
            "Local Sports Recap",
            "<main><article><h1>Weekend Marathon Results</h1>"
            "<p>Published 6 hours ago</p>"
            "<p>Over eight thousand runners completed the scenic riverfront marathon course under clear skies.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="noise_live_readers_count",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=_page(
            "Policy Briefing",
            "<main><article><h1>Public Library Hours</h1>"
            "<p>42 people reading now</p>"
            "<p>All neighborhood branch libraries will remain open until eight in the evening on weekdays.</p></article></main>",
        ),
        after_html=_page(
            "Policy Briefing",
            "<main><article><h1>Public Library Hours</h1>"
            "<p>119 people reading now</p>"
            "<p>All neighborhood branch libraries will remain open until eight in the evening on weekdays.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="noise_inline_timestamp_and_views",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=_page(
            "Civic Budget Note",
            "<main><article><h1>Civic Budget Approval</h1>"
            "<p>The city council approved the annual parks and sanitation budget. | Updated 5 minutes ago</p>"
            "<p>Public works projects will begin in the central district after tender review.</p></article></main>",
        ),
        after_html=_page(
            "Civic Budget Note",
            "<main><article><h1>Civic Budget Approval</h1>"
            "<p>The city council approved the annual parks and sanitation budget. | Updated 22 minutes ago</p>"
            "<p>Public works projects will begin in the central district after tender review.</p></article></main>",
        ),
    ),
    ChangeFixture(
        name="noise_nav_and_footer_change",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=(
            "<!doctype html><html><head><title>Research Summary</title></head><body>"
            "<nav><a href='/'>Home</a> <a href='/promo-a'>Spring Sale</a></nav>"
            "<main><article><h1>Solar Efficiency Study</h1>"
            "<p>Laboratory cells achieved consistent energy conversion across repeated thermal cycles.</p>"
            "<p>Field trials will evaluate long-term durability in desert climates.</p></article></main>"
            "<footer>Session ID 11111 - All rights reserved</footer></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Research Summary</title></head><body>"
            "<nav><a href='/'>Home</a> <a href='/promo-b'>Summer Sale</a> <a href='/login'>Sign in</a></nav>"
            "<main><article><h1>Solar Efficiency Study</h1>"
            "<p>Laboratory cells achieved consistent energy conversion across repeated thermal cycles.</p>"
            "<p>Field trials will evaluate long-term durability in desert climates.</p></article></main>"
            "<footer>Session ID 99999 - Updated footer links</footer></body></html>"
        ),
    ),
    ChangeFixture(
        name="noise_sponsored_label",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=_page(
            "Gardening Guide",
            "<main><article><h1>Container Herb Gardening</h1>"
            "<p>Sponsored content</p>"
            "<p>Basil and mint thrive on sunny balconies when watered evenly in well-draining soil.</p></article></main>",
        ),
        after_html=_page(
            "Gardening Guide",
            "<main><article><h1>Container Herb Gardening</h1>"
            "<p>Advertisement</p>"
            "<p>Basil and mint thrive on sunny balconies when watered evenly in well-draining soil.</p></article></main>",
        ),
    ),
)
