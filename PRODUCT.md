# Product

Riya needs to find who still needs an event and get that event to them without disrupting apps that already processed it. The main view puts each receiver’s outstanding count and recovery action above the log. An event opens into its original payload, destination URLs, and attempts.

Provider retries are useful but live in separate systems. Hookdeck has event and attempt views and retry workflows. Svix exposes endpoint failures and bulk recovery. Relay Desk starts from the destination that needs action and keeps the evidence a click away. [Hookdeck events and attempts](https://hookdeck.com/docs/events) · [Svix retry schedule](https://docs.svix.com/retries)

The additional feature is the recovery summary’s oldest outstanding event per destination. A count tells Riya the size of a recovery. The oldest event helps her connect it to an outage window before replaying. An alerts integration and a trend chart would take more setup and do less for the immediate recovery decision.

After reviewing the outage flow, we also tested what happens if Relay Desk goes offline before it sees a payment. The Stripe recovery demo checks a separate fake provider history and surfaces payments recovered from it. A later webhook with the same provider event ID leaves the existing deliveries in place.

The interface uses a restrained green and paper palette, a prominent heading, and rust only where a delivery needs attention. The first implementation exposed delivery states as technical queue values in the API. The dashboard translates them into operator language and makes the destinations independently legible on narrow screens. The action controls stay beside the affected receiver and inspection keeps the payload and responses in one view.

The first release uses two configured receivers and three sample sources. I would next test whether engineers can identify the affected receiver and complete a correct recovery within a minute using only the dashboard. That would guide whether to invest in notifications or faster filtering first.
