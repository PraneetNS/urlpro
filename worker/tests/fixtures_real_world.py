"""20 realistic before/after HTML fixtures modeled on real shopping, job, policy, and news pages.

Written BEFORE any Phase 3 round-2 detector changes. Do not tune fixtures to pass.
"""
# ruff: noqa: E501

from __future__ import annotations

from tests.fixtures_change_detection import ChangeFixture

REAL_WORLD_FIXTURES: tuple[ChangeFixture, ...] = (
    # =========================================================================
    # SHOPPING PAGES (5)
    # =========================================================================
    ChangeFixture(
        name="rw_shop_sale_ends_current_equals_list_price",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=(
            "<!doctype html><html><head><title>AeroBook 15 Laptop - ShopMart</title></head><body>"
            "<main><article><h1>AeroBook 15 Laptop</h1>"
            "<p>Lightweight 15-inch productivity laptop with 16 GB RAM, 512 GB NVMe SSD, and full-day battery.</p></article>"
            "<aside class='buy-box'>"
            "<div class='current-price'>₹49,999</div>"
            "<div class='list-price'><s>₹59,999</s></div>"
            "<div class='rating'>4.5 out of 5 stars (1,240 ratings)</div>"
            "<div class='stock'>Only 4 left in stock</div>"
            "</aside></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>AeroBook 15 Laptop - ShopMart</title></head><body>"
            "<main><article><h1>AeroBook 15 Laptop</h1>"
            "<p>Lightweight 15-inch productivity laptop with 16 GB RAM, 512 GB NVMe SSD, and full-day battery.</p></article>"
            "<aside class='buy-box'>"
            "<div class='current-price'>₹59,999</div>"
            "<div class='list-price'><s>₹59,999</s></div>"
            "<div class='rating'>4.5 out of 5 stars (1,240 ratings)</div>"
            "<div class='stock'>Only 4 left in stock</div>"
            "</aside></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_shop_noise_ratings_stock_delivery_countdown",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=(
            "<!doctype html><html><head><title>Espresso Machine - HomeGoods</title></head><body>"
            "<main><article><h1>Barista Compact Espresso Machine</h1>"
            "<p>Stainless steel boiler heats in forty seconds with a commercial-grade steam wand for microfoam.</p>"
            "<p>4.6 out of 5 stars (1,284 ratings)</p>"
            "<p>342 customer reviews</p>"
            "<p>Only 5 left in stock</p>"
            "<p>Order within 4 hrs 15 mins for delivery tomorrow</p>"
            "</article>"
            "<aside class='buy-box'><div class='sale-price'>₹24,990</div></aside>"
            "</main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Espresso Machine - HomeGoods</title></head><body>"
            "<main><article><h1>Barista Compact Espresso Machine</h1>"
            "<p>Stainless steel boiler heats in forty seconds with a commercial-grade steam wand for microfoam.</p>"
            "<p>4.7 out of 5 stars (1,319 ratings)</p>"
            "<p>358 customer reviews</p>"
            "<p>Only 2 left in stock</p>"
            "<p>Order within 1 hr 42 mins for delivery tomorrow</p>"
            "</article>"
            "<aside class='buy-box'><div class='sale-price'>₹24,990</div></aside>"
            "</main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_shop_noise_related_carousel_prices_change",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=(
            "<!doctype html><html><head><title>Mechanical Keyboard - TechBazaar</title></head><body>"
            "<main><article><h1>Tactile 75% Mechanical Keyboard</h1>"
            "<p>Hot-swappable switches, gasket mount acoustics, and dual wireless connectivity for desk setups.</p></article>"
            "<aside class='buy-box'><div class='current-price'>₹7,499</div></aside>"
            "<section class='related-products carousel'>"
            "<h2>Customers also bought</h2>"
            "<div class='card'><span class='price'>₹1,299</span></div>"
            "<div class='card'><span class='price'>₹3,499</span></div>"
            "</section></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Mechanical Keyboard - TechBazaar</title></head><body>"
            "<main><article><h1>Tactile 75% Mechanical Keyboard</h1>"
            "<p>Hot-swappable switches, gasket mount acoustics, and dual wireless connectivity for desk setups.</p></article>"
            "<aside class='buy-box'><div class='current-price'>₹7,499</div></aside>"
            "<section class='related-products carousel'>"
            "<h2>Customers also bought</h2>"
            "<div class='card'><span class='price'>₹1,899</span></div>"
            "<div class='card'><span class='price'>₹4,199</span></div>"
            "</section></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_shop_return_window_number_words_shortened",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=(
            "<!doctype html><html><head><title>Running Shoes - StrideStore</title></head><body>"
            "<main><article><h1>CloudPace Running Shoes</h1>"
            "<p>Responsive foam midsole cushions daily road training across wet and dry pavement.</p>"
            "<p>Unworn pairs are eligible for free returns within thirty days of delivery.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Running Shoes - StrideStore</title></head><body>"
            "<main><article><h1>CloudPace Running Shoes</h1>"
            "<p>Responsive foam midsole cushions daily road training across wet and dry pavement.</p>"
            "<p>Unworn pairs are eligible for free returns within seven days of delivery.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_shop_shipping_fee_added",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=(
            "<!doctype html><html><head><title>Ceramic Cookware Set</title></head><body>"
            "<main><article><h1>Eight-Piece Ceramic Cookware Set</h1>"
            "<p>Non-toxic ceramic coating works on induction, gas, and electric stovetops without warping.</p>"
            "<p>Free standard delivery on orders above ₹999 nationwide.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Ceramic Cookware Set</title></head><body>"
            "<main><article><h1>Eight-Piece Ceramic Cookware Set</h1>"
            "<p>Non-toxic ceramic coating works on induction, gas, and electric stovetops without warping.</p>"
            "<p>Free standard delivery on orders above ₹2,499 nationwide.</p>"
            "</article></main></body></html>"
        ),
    ),
    # =========================================================================
    # JOB POSTING PAGES (5)
    # =========================================================================
    ChangeFixture(
        name="rw_job_salary_band_lowered",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=(
            "<!doctype html><html><head><title>Senior Backend Engineer - Acme Careers</title></head><body>"
            "<main><article><h1>Senior Backend Engineer</h1>"
            "<p>Build resilient distributed data pipelines in Python and PostgreSQL for high-throughput services.</p>"
            "<p>Base compensation range is $165,000 – $195,000 per year plus equity and health benefits.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Senior Backend Engineer - Acme Careers</title></head><body>"
            "<main><article><h1>Senior Backend Engineer</h1>"
            "<p>Build resilient distributed data pipelines in Python and PostgreSQL for high-throughput services.</p>"
            "<p>Base compensation range is $140,000 – $170,000 per year plus equity and health benefits.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_job_remote_to_hybrid_obligation",
        category="obligation",
        expect_flagged=True,
        expected_kinds=frozenset({"edited", "obligation", "negation"}),
        before_html=(
            "<!doctype html><html><head><title>Product Designer - Orbit Labs</title></head><body>"
            "<main><article><h1>Product Designer</h1>"
            "<p>Partner with engineers and researchers to craft clear, accessible workflows for mobile users.</p>"
            "<p>Team members may work from the Bengaluru office on Tuesdays and Thursdays.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Product Designer - Orbit Labs</title></head><body>"
            "<main><article><h1>Product Designer</h1>"
            "<p>Partner with engineers and researchers to craft clear, accessible workflows for mobile users.</p>"
            "<p>Team members must work from the Bengaluru office on Tuesdays and Thursdays.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_job_visa_sponsorship_negated",
        category="negation",
        expect_flagged=True,
        expected_kinds=frozenset({"negation"}),
        before_html=(
            "<!doctype html><html><head><title>ML Infrastructure Engineer</title></head><body>"
            "<main><article><h1>ML Infrastructure Engineer</h1>"
            "<p>Optimize CPU inference clusters and observability tooling across regional deployments.</p>"
            "<p>Visa sponsorship is available for qualified international applicants.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>ML Infrastructure Engineer</title></head><body>"
            "<main><article><h1>ML Infrastructure Engineer</h1>"
            "<p>Optimize CPU inference clusters and observability tooling across regional deployments.</p>"
            "<p>Visa sponsorship is not available for qualified international applicants.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_job_application_deadline_moved",
        category="date",
        expect_flagged=True,
        expected_kinds=frozenset({"date"}),
        before_html=(
            "<!doctype html><html><head><title>Summer Research Intern 2026</title></head><body>"
            "<main><article><h1>Summer Research Intern</h1>"
            "<p>Work alongside systems researchers on open-source verification benchmarks for twelve weeks.</p>"
            "<p>Applications close on May 15, 2026 and interviews begin the following week.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Summer Research Intern 2026</title></head><body>"
            "<main><article><h1>Summer Research Intern</h1>"
            "<p>Work alongside systems researchers on open-source verification benchmarks for twelve weeks.</p>"
            "<p>Applications close on April 20, 2026 and interviews begin the following week.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_job_noise_applicant_count_and_posted_ago",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=(
            "<!doctype html><html><head><title>Frontend Engineer - CloudNine</title></head><body>"
            "<main><article><h1>Frontend Engineer</h1>"
            "<p>Posted 3 days ago</p>"
            "<p>Build fast React and TypeScript interfaces with strong keyboard accessibility and test coverage.</p>"
            "<p>145 views</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Frontend Engineer - CloudNine</title></head><body>"
            "<main><article><h1>Frontend Engineer</h1>"
            "<p>Posted 5 days ago</p>"
            "<p>Build fast React and TypeScript interfaces with strong keyboard accessibility and test coverage.</p>"
            "<p>210 views</p>"
            "</article></main></body></html>"
        ),
    ),
    # =========================================================================
    # POLICY / TERMS PAGES (5)
    # =========================================================================
    ChangeFixture(
        name="rw_policy_breach_notification_shall_to_may",
        category="obligation",
        expect_flagged=True,
        expected_kinds=frozenset({"edited", "obligation"}),
        before_html=(
            "<!doctype html><html><head><title>Security Policy</title></head><body>"
            "<main><article><h1>Incident Response Policy</h1>"
            "<p>We maintain continuous audit logging across production databases and identity providers.</p>"
            "<p>In the event of unauthorized data access, the company shall notify affected customers promptly.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Security Policy</title></head><body>"
            "<main><article><h1>Incident Response Policy</h1>"
            "<p>We maintain continuous audit logging across production databases and identity providers.</p>"
            "<p>In the event of unauthorized data access, the company may notify affected customers promptly.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_policy_data_retention_number_word_changed",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=(
            "<!doctype html><html><head><title>Data Retention Schedule</title></head><body>"
            "<main><article><h1>Data Retention Schedule</h1>"
            "<p>Deleted workspace files are moved to a quarantine bucket before irreversible erasure.</p>"
            "<p>Backup snapshots are retained for ninety days before permanent deletion.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Data Retention Schedule</title></head><body>"
            "<main><article><h1>Data Retention Schedule</h1>"
            "<p>Deleted workspace files are moved to a quarantine bucket before irreversible erasure.</p>"
            "<p>Backup snapshots are retained for three hundred days before permanent deletion.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_policy_ai_training_opt_out_removed",
        category="removed_clause",
        expect_flagged=True,
        expected_kinds=frozenset({"removed"}),
        before_html=(
            "<!doctype html><html><head><title>Acceptable Use and Privacy</title></head><body>"
            "<main><article><h1>Customer Content Policy</h1>"
            "<p>You retain full ownership of all documents and source code uploaded to your workspace.</p>"
            "<p>Customer workspace content is strictly excluded from automated model training pipelines.</p>"
            "<p>Administrators may export workspace archives at any time in standard JSON format.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Acceptable Use and Privacy</title></head><body>"
            "<main><article><h1>Customer Content Policy</h1>"
            "<p>You retain full ownership of all documents and source code uploaded to your workspace.</p>"
            "<p>Administrators may export workspace archives at any time in standard JSON format.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_policy_effective_date_shifted",
        category="date",
        expect_flagged=True,
        expected_kinds=frozenset({"date"}),
        before_html=(
            "<!doctype html><html><head><title>Updated Terms of Use</title></head><body>"
            "<main><article><h1>Updated Terms of Use</h1>"
            "<p>Please review the revised arbitration and billing clauses applicable to all accounts.</p>"
            "<p>These revised terms take effect on 1 July 2026 for existing subscribers.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Updated Terms of Use</title></head><body>"
            "<main><article><h1>Updated Terms of Use</h1>"
            "<p>Please review the revised arbitration and billing clauses applicable to all accounts.</p>"
            "<p>These revised terms take effect on 1 June 2026 for existing subscribers.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_policy_will_not_share_reversed",
        category="negation",
        expect_flagged=True,
        expected_kinds=frozenset({"negation"}),
        before_html=(
            "<!doctype html><html><head><title>Telemetry Policy</title></head><body>"
            "<main><article><h1>Crash Telemetry</h1>"
            "<p>Crash dumps help our engineers diagnose memory corruption on desktop releases.</p>"
            "<p>We will not share crash telemetry with third-party marketing partners.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Telemetry Policy</title></head><body>"
            "<main><article><h1>Crash Telemetry</h1>"
            "<p>Crash dumps help our engineers diagnose memory corruption on desktop releases.</p>"
            "<p>We will share crash telemetry with third-party marketing partners.</p>"
            "</article></main></body></html>"
        ),
    ),
    # =========================================================================
    # NEWS / EDITORIAL PAGES (5)
    # =========================================================================
    ChangeFixture(
        name="rw_news_headline_stealth_edit",
        category="title",
        expect_flagged=True,
        expected_kinds=frozenset({"title"}),
        before_html=(
            "<!doctype html><html><head><title>Central Bank Signals Rate Cut in August</title></head><body>"
            "<main><article><h1>Central Bank Signals Rate Cut in August</h1>"
            "<p>Committee minutes highlighted cooling core inflation and steady industrial output across manufacturing hubs.</p>"
            "<p>Economists surveyed before the release expect borrowing costs to ease gradually.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Central Bank Holds Rates Steady Amid Inflation Risk</title></head><body>"
            "<main><article><h1>Central Bank Signals Rate Cut in August</h1>"
            "<p>Committee minutes highlighted cooling core inflation and steady industrial output across manufacturing hubs.</p>"
            "<p>Economists surveyed before the release expect borrowing costs to ease gradually.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_news_budget_figure_corrected_inr_crore",
        category="price",
        expect_flagged=True,
        expected_kinds=frozenset({"number"}),
        before_html=(
            "<!doctype html><html><head><title>Metro Expansion Approved</title></head><body>"
            "<main><article><h1>Phase Three Metro Corridor Approved</h1>"
            "<p>The state cabinet cleared the elevated rail link connecting the airport to eastern technology parks.</p>"
            "<p>Total project outlay is estimated at ₹15,611 crore over five years.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Metro Expansion Approved</title></head><body>"
            "<main><article><h1>Phase Three Metro Corridor Approved</h1>"
            "<p>The state cabinet cleared the elevated rail link connecting the airport to eastern technology parks.</p>"
            "<p>Total project outlay is estimated at ₹18,450 crore over five years.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_news_correction_denial_inserted",
        category="negation",
        expect_flagged=True,
        expected_kinds=frozenset({"negation"}),
        before_html=(
            "<!doctype html><html><head><title>Grid Outage Report</title></head><body>"
            "<main><article><h1>Substation Outage Investigation</h1>"
            "<p>Power was restored to southern districts within ninety minutes of the transformer fault.</p>"
            "<p>Utility officials confirmed that hospital backup generators were affected by the surge.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Grid Outage Report</title></head><body>"
            "<main><article><h1>Substation Outage Investigation</h1>"
            "<p>Power was restored to southern districts within ninety minutes of the transformer fault.</p>"
            "<p>Utility officials confirmed that hospital backup generators were not affected by the surge.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_news_noise_updated_ago_and_live_readers",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=(
            "<!doctype html><html><head><title>Monsoon Forecast 2026</title></head><body>"
            "<main><article><h1>Meteorological Department Releases Monsoon Outlook</h1>"
            "<p>Updated 8 minutes ago</p>"
            "<p>312 people reading now</p>"
            "<p>Seasonal rainfall across peninsular plains is forecast to stay close to the long-period average.</p>"
            "<p>Reservoir levels in major river basins remain healthy ahead of the sowing season.</p>"
            "</article></main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Monsoon Forecast 2026</title></head><body>"
            "<main><article><h1>Meteorological Department Releases Monsoon Outlook</h1>"
            "<p>Updated 27 minutes ago</p>"
            "<p>540 people reading now</p>"
            "<p>Seasonal rainfall across peninsular plains is forecast to stay close to the long-period average.</p>"
            "<p>Reservoir levels in major river basins remain healthy ahead of the sowing season.</p>"
            "</article></main></body></html>"
        ),
    ),
    ChangeFixture(
        name="rw_news_noise_recommended_reads_sidebar",
        category="noise",
        expect_flagged=False,
        expected_kinds=frozenset(),
        before_html=(
            "<!doctype html><html><head><title>Port Freight Record</title></head><body>"
            "<main><article><h1>Container Terminals Post Record Annual Volume</h1>"
            "<p>Automated crane scheduling reduced average vessel turnaround times across deep-water berths.</p>"
            "<p>Exporters cited smoother customs clearance for perishable agricultural shipments.</p>"
            "</article>"
            "<aside class='recommended-articles'><p>Recommended for you</p><div class='price'>₹499/year</div></aside>"
            "</main></body></html>"
        ),
        after_html=(
            "<!doctype html><html><head><title>Port Freight Record</title></head><body>"
            "<main><article><h1>Container Terminals Post Record Annual Volume</h1>"
            "<p>Automated crane scheduling reduced average vessel turnaround times across deep-water berths.</p>"
            "<p>Exporters cited smoother customs clearance for perishable agricultural shipments.</p>"
            "</article>"
            "<aside class='recommended-articles'><p>Recommended for you</p><div class='price'>₹799/year</div></aside>"
            "</main></body></html>"
        ),
    ),
)
