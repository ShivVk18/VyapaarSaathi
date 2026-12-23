import type { Metadata } from "next"
import Link from "next/link"
import { BellRing, Clock3, IndianRupee, Languages, Plus, ShieldCheck, Tags } from "lucide-react"

import "./landing.css"

export const metadata: Metadata = {
  title: { absolute: "VyapaarSaathi: WhatsApp re-orders for FMCG distributors" },
  description: "Reads your retailers' WhatsApp orders, quotes them from your price list and follows up until they are booked.",
  robots: { index: true, follow: true },
}

function Light() {
  return (
    <div className="lp-light" aria-hidden="true">
      <span className="l1" />
      <span className="l2" />
      <span className="l3" />
      <span className="l4" />
    </div>
  )
}

function QuotationCard({ i }: { i?: number }) {
  return (
    <article className="lp-card" style={i === undefined ? undefined : ({ "--i": i } as React.CSSProperties)} aria-label="Example quotation">
      <div className="lp-quote-head">
        <h3>Quotation QTN-000014</h3>
        <span>valid 24 hours</span>
      </div>
      <ul className="lp-lines">
        <li>
          <span>
            Maggi Masala Noodles
            <small className="num">3 carton × ₹576</small>
          </span>
          <span className="num">₹1,728</span>
        </li>
        <li>
          <span>
            Tata Salt 1kg
            <small className="num">4 packet × ₹28</small>
          </span>
          <span className="num">₹112</span>
        </li>
      </ul>
      <div className="lp-total">
        <span>Total for Gupta Kirana Store</span>
        <strong className="num">₹1,840</strong>
      </div>
      <p className="lp-note">Order karne ke liye &lsquo;haan&rsquo; likhein.</p>
    </article>
  )
}

export default function Landing() {
  return (
    <div className="lp">
      <header className="lp-nav">
        <div className="container">
          <Link href="/" className="lp-wordmark">
            VyapaarSaathi
          </Link>
          <nav className="lp-nav-links" aria-label="Sections">
            <a className="link" href="#flow">
              How a re-order runs
            </a>
            <a className="link" href="#languages">
              Languages
            </a>
            <a className="link" href="#questions">
              Questions
            </a>
          </nav>
          <div className="lp-nav-actions">
            <Link className="link" href="/login">
              Log in
            </Link>
            <Link className="btn btn-primary" href="/dashboard">
              Open the dashboard
            </Link>
          </div>
        </div>
      </header>

      <main>
        <section className="lp-hero">
          <Light />
          <div className="container" style={{ position: "relative", zIndex: 10 }}>
            <h1>Kirana orders, quoted before the chai cools</h1>
            <p className="lede">Quotes your retailers&rsquo; WhatsApp orders and follows up until they&rsquo;re booked.</p>
            <div className="actions">
              <Link className="btn btn-primary" href="/signup">
                Set up your distributorship
              </Link>
              <a className="btn btn-quiet" href="#flow">
                Follow one re-order
              </a>
            </div>

            <div className="lp-stage">
              <div className="lp-stage-cards">
                <div className="lp-col lp-col-left">
                  <article className="lp-card" style={{ "--i": 0 } as React.CSSProperties}>
                    <div className="lp-who">
                      <span className="lp-avatar shop">GK</span>
                      <span>
                        <b>Gupta Kirana Store</b>
                        <small>on WhatsApp, 2:50 pm</small>
                      </span>
                    </div>
                    <p className="lp-bubble">3 carton Maggi aur 4 Tata Salt ka rate batao</p>
                  </article>
                  <article className="lp-card lp-chip" style={{ "--i": 3 } as React.CSSProperties}>
                    <Tags size={18} aria-hidden="true" />
                    <p>
                      Saved to Kipps CMS
                      <small>tag quotation_sent</small>
                    </p>
                  </article>
                </div>

                <QuotationCard i={1} />

                <div className="lp-col lp-col-right">
                  <article className="lp-card lp-chip" style={{ "--i": 2 } as React.CSSProperties}>
                    <BellRing size={18} aria-hidden="true" />
                    <p>
                      Reminder scheduled
                      <small>if there&rsquo;s no reply in 2 hours</small>
                    </p>
                  </article>
                  <article className="lp-card" style={{ "--i": 4 } as React.CSSProperties}>
                    <div className="lp-who">
                      <span className="lp-avatar shop">GK</span>
                      <span>
                        <b>Gupta Kirana Store</b>
                        <small>a minute later</small>
                      </span>
                    </div>
                    <p className="lp-bubble">haan</p>
                    <p className="lp-note">Order ORD-000021 waits for your approval.</p>
                  </article>
                </div>
              </div>
            </div>
          </div>
        </section>

        <section className="lp-section">
          <div className="container">
            <div className="lp-head">
              <h2>Built for the way shops order</h2>
            </div>
            <div className="lp-traits">
              <div className="lp-trait">
                <div className="lp-orb o1">
                  <Languages size={22} aria-hidden="true" />
                </div>
                <h3>It reads Hinglish</h3>
                <p>&lsquo;3 peti Maggi bhejo&rsquo;, &lsquo;2L wala&rsquo;, &lsquo;aur 2 Lifebuoy bhi&rsquo;: read the way your salesman would.</p>
              </div>
              <div className="lp-trait">
                <div className="lp-orb o2">
                  <IndianRupee size={22} aria-hidden="true" />
                </div>
                <h3>Your rates, never guessed</h3>
                <p>Every price comes from your list, with each shop&rsquo;s own rate and today&rsquo;s stock.</p>
              </div>
              <div className="lp-trait">
                <div className="lp-orb o3">
                  <ShieldCheck size={22} aria-hidden="true" />
                </div>
                <h3>You sign off on money</h3>
                <p>Orders over a credit limit wait for you. Haggling goes to a person.</p>
              </div>
            </div>
          </div>
        </section>

        <section className="lp-section" id="flow">
          <div className="container">
            <div className="lp-head">
              <h2>From one message to a booked order</h2>
            </div>
            <ol className="lp-steps">
              <li className="lp-step">
                <div className="lp-step-text">
                  <span className="lp-step-no">1</span>
                  <h3>The shop asks, in its own words</h3>
                  <p>A retailer writes to your Kipps.AI WhatsApp number, exactly as they would to your salesman.</p>
                </div>
                <div className="lp-panel p1">
                  <article className="lp-card">
                    <div className="lp-who">
                      <span className="lp-avatar shop">GK</span>
                      <span>
                        <b>Gupta Kirana Store</b>
                        <small>on WhatsApp</small>
                      </span>
                    </div>
                    <p className="lp-bubble">3 carton Maggi aur 4 Tata Salt ka rate batao</p>
                  </article>
                </div>
              </li>
              <li className="lp-step">
                <div className="lp-step-text">
                  <span className="lp-step-no">2</span>
                  <h3>A quotation goes out in seconds</h3>
                  <p>Items, this shop&rsquo;s price, the total and how long it holds, as an approved WhatsApp template.</p>
                </div>
                <div className="lp-panel p2">
                  <QuotationCard />
                </div>
              </li>
              <li className="lp-step">
                <div className="lp-step-text">
                  <span className="lp-step-no">3</span>
                  <h3>Silence gets a reminder</h3>
                  <p>No reply in two hours? The follow-up goes out by itself, once.</p>
                </div>
                <div className="lp-panel p3">
                  <article className="lp-card">
                    <div className="lp-who">
                      <span className="lp-avatar agent">
                        <Clock3 size={16} aria-hidden="true" />
                      </span>
                      <span>
                        <b>Sharma Traders</b>
                        <small>2 hours later</small>
                      </span>
                    </div>
                    <p className="lp-bubble out">Sharma Traders: namaste Gupta Kirana Store, aapki quotation QTN-000014 (3 carton Maggi, 4 Tata Salt, total ₹1,840) kal 2:50 pm tak valid hai. Kya order confirm karna hai? &lsquo;haan&rsquo; likhein.</p>
                  </article>
                </div>
              </li>
              <li className="lp-step">
                <div className="lp-step-text">
                  <span className="lp-step-no">4</span>
                  <h3>&lsquo;Haan&rsquo; books the order</h3>
                  <p>The quotation becomes an order at the quoted prices, and the shop moves stage in Kipps CMS.</p>
                </div>
                <div className="lp-panel p4">
                  <article className="lp-card">
                    <div className="lp-who">
                      <span className="lp-avatar shop">GK</span>
                      <span>
                        <b>Gupta Kirana Store</b>
                        <small>Kipps contact</small>
                      </span>
                    </div>
                    <div className="lp-tags">
                      <span className="lp-tag">sales_inquiry</span>
                      <span className="lp-tag on">order_converted</span>
                    </div>
                    <div className="lp-fields">
                      <div>
                        <span>vs_quotation_number</span>
                        <b>QTN-000014</b>
                      </div>
                      <div>
                        <span>vs_order_number</span>
                        <b>ORD-000021</b>
                      </div>
                      <div>
                        <span>vs_quotation_total</span>
                        <b className="num">1840.00</b>
                      </div>
                    </div>
                  </article>
                </div>
              </li>
            </ol>
          </div>
        </section>

        <section className="lp-section" id="languages">
          <div className="container">
            <div className="lp-head">
              <h2>Each shop hears back in its language</h2>
              <p>The same confirmation, as three retailers receive it.</p>
            </div>
            <div className="lp-langs">
              <div className="lp-lang">
                <h3>Hinglish</h3>
                <p className="lp-bubble">Sharma Traders: aapka order ORD-000020 (₹2,416.00) confirm ho gaya hai. Dhanyavaad!</p>
              </div>
              <div className="lp-lang">
                <h3>हिन्दी</h3>
                <p className="lp-bubble" lang="hi">
                  Sharma Traders: आपका ऑर्डर ORD-000019 (₹1,152.00) कन्फर्म हो गया है। धन्यवाद!
                </p>
              </div>
              <div className="lp-lang">
                <h3>English</h3>
                <p className="lp-bubble">Sharma Traders: your order ORD-000018 for ₹1,236.00 is confirmed. Thank you!</p>
              </div>
            </div>
          </div>
        </section>

        <div className="container">
          <section className="lp-band">
            <div>
              <h2>Your team keeps the keys</h2>
              <p>The agent drafts and chases. People approve credit, take over a chat and confirm every order.</p>
              <Link className="btn btn-light" href="/dashboard">
                Open the dashboard
              </Link>
            </div>
            <ul>
              <li>
                <b>Approvals</b>
                <span>Orders past a shop&rsquo;s credit limit wait for one click.</span>
              </li>
              <li>
                <b>Hand-off</b>
                <span>A request for a lower rate goes to a person, and the agent stays quiet.</span>
              </li>
              <li>
                <b>Every conversation</b>
                <span>Each message, quotation and follow-up, in one place.</span>
              </li>
            </ul>
          </section>
        </div>

        <section className="lp-section" id="questions">
          <div className="container lp-faq">
            <div className="lp-head">
              <h2>Questions distributors ask</h2>
            </div>
            <div>
              <details>
                <summary>
                  Do my retailers need a new app?
                  <Plus size={18} aria-hidden="true" />
                </summary>
                <p>No. They keep writing on WhatsApp, to your number.</p>
              </details>
              <details>
                <summary>
                  Where do the prices come from?
                  <Plus size={18} aria-hidden="true" />
                </summary>
                <p>Your own price list and stock, including special rates for each shop. The agent never sets a price.</p>
              </details>
              <details>
                <summary>
                  What if a message is unclear?
                  <Plus size={18} aria-hidden="true" />
                </summary>
                <p>It asks which product was meant, or hands the chat to your team. It does not guess.</p>
              </details>
              <details>
                <summary>
                  How does it use Kipps.AI?
                  <Plus size={18} aria-hidden="true" />
                </summary>
                <p>Messages arrive through your Kipps WhatsApp agent, and every shop is a Kipps contact with tags and fields that follow the sale.</p>
              </details>
            </div>
          </div>
        </section>

        <section className="lp-close">
          <Light />
          <h2>Let the counter answer while you sleep</h2>
          <div className="actions">
            <Link className="btn btn-primary" href="/signup">
              Set up your distributorship
            </Link>
            <Link className="btn btn-quiet" href="/login">
              Log in
            </Link>
          </div>
        </section>
      </main>

      <footer className="lp-foot">
        <div className="container">
          <div>
            <span className="lp-wordmark">VyapaarSaathi</span>
            <p>Built on Kipps.AI for the Kipps.AI Developer Hackathon, Season 2.</p>
          </div>
          <nav aria-label="Footer">
            <Link className="link" href="/login">
              Log in
            </Link>
            <Link className="link" href="/signup">
              Create an account
            </Link>
            <Link className="link" href="/dashboard">
              Dashboard
            </Link>
          </nav>
        </div>
      </footer>
    </div>
  )
}
