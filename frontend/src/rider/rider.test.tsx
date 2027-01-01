import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { OrderPage } from "../pages/OrderPage";
import { fakeApi, renderAt } from "../test/render";
import { RiderHome } from "./RiderApp";

const RIDER = {
  id: "d1",
  name: "Demo Rider",
  email: "rider@x.dev",
  role: "RIDER",
};
const stop = (over: object) => ({
  id: "o1",
  sequence: 1,
  deliver_by: new Date(Date.now() + 20 * 60_000).toISOString(),
  status: "READY",
  restaurant_name: "Marwar Rasoi",
  restaurant_address: "Sector 21",
  restaurant_latitude: "30.727",
  restaurant_longitude: "76.793",
  delivery_address: "House 12, Sector 22-B",
  delivery_latitude: "30.7333",
  delivery_longitude: "76.7794",
  distance_km: "2.0",
  item_count: 1,
  rider_pay: "32.00",
  assigned_at: new Date().toISOString(),
  created_at: new Date().toISOString(),
  ...over,
});
const day = (over: object = {}) => ({
  online: true,
  account_status: "ACTIVE",
  vehicle: "BIKE",
  max_orders: 2,
  location: { lat: 30.7333, lng: 76.7794 },
  pickup_radius_km: "5.00",
  offer: null,
  active: [],
  delivered_today: [],
  deliveries_today: 0,
  earnings_today: "0",
  ...over,
});
const OFFER = {
  assignment_id: "a1",
  expires_at: new Date(Date.now() + 40_000).toISOString(),
  restaurant_name: "Marwar Rasoi",
  restaurant_address: "Sector 21",
  order_count: 2,
  item_count: 3,
  total_distance_km: "3.1",
  rider_pay: "70",
  deliver_by: new Date(Date.now() + 25 * 60_000).toISOString(),
};

const trip = (over: object) => ({
  batch_id: "b1",
  order_count: 1,
  item_count: 2,
  total_distance_km: "2.0",
  rider_pay: "32.00",
  deliver_by: new Date(Date.now() + 30 * 60_000).toISOString(),
  fits_your_bag: true,
  offered_to_you: false,
  ...over,
});
const RESTAURANTS = [
  {
    restaurant_id: "r1",
    name: "Marwar Rasoi",
    address: "Sector 21",
    latitude: "30.727",
    longitude: "76.793",
    distance_km: "1.2",
    batches: [trip({}), trip({ batch_id: "b2", offered_to_you: true })],
    waiting: null,
  },
  {
    restaurant_id: "r2",
    name: "Pal Dhaba",
    address: "Sector 28",
    latitude: "30.721",
    longitude: "76.805",
    distance_km: "3.4",
    batches: [
      trip({
        batch_id: "b3",
        order_count: 2,
        item_count: 3,
        fits_your_bag: false,
      }),
    ],
    waiting: null,
  },
];
const BOARD = (restaurants: object[] = [], outside = 0) => ({
  online: true,
  location: { lat: 30.7333, lng: 76.7794 },
  radius_km: "5.00",
  restaurants,
  outside_range: outside,
  nearest_outside_km: outside ? "7.2" : null,
});

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  sessionStorage.setItem("qs.token", "test-token");
});

describe("Rider", () => {
  it("asks where the rider is first, and going online sends that spot", async () => {
    let online = false;
    const api = fakeApi((url, request) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me")
        return {
          body: day({
            online,
            location: online ? { lat: 30.723, lng: 76.7595 } : null,
          }),
        };
      if (url.pathname === "/api/v1/rider/nearby") return { body: BOARD() };
      if (url.pathname === "/api/v1/locations/cities")
        return {
          body: [
            {
              city: "Chandigarh",
              state: "Chandigarh",
              stores: 6,
              latitude: "30.7310",
              longitude: "76.7800",
              pincode: "160017",
            },
          ],
        };
      if (url.pathname === "/api/v1/locations/search")
        return {
          body: [
            {
              pincode: "160022",
              area: "Sector 35",
              district: "Chandigarh",
              state: "Chandigarh",
              latitude: "30.723000",
              longitude: "76.759500",
              approximate: false,
              label: "x",
            },
          ],
        };
      if (url.pathname === "/api/v1/rider/status" && request.method === "PUT") {
        online = true;
        return {
          body: {
            user_id: "d1",
            is_online: true,
            vehicle: "BIKE",
            max_orders: 2,
            last_seen_at: null,
          },
        };
      }
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    expect(
      await screen.findByRole("heading", { name: "Where are you right now?" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^Go online at/ }),
    ).not.toBeInTheDocument(); // nothing chosen yet
    expect(
      await screen.findByRole("button", { name: /Chandigarh/ }),
    ).toBeInTheDocument(); // cities with stores
    await userEvent.type(screen.getByLabelText("Pincode or area"), "160022");
    await userEvent.click(
      await screen.findByRole("button", { name: /160022 Sector 35/ }),
    );
    expect(api.calls.find((c) => c.method === "PUT")?.body).toEqual({
      online: true,
      location: { lat: 30.723, lng: 76.7595 },
    });
    expect(
      await screen.findByRole("heading", {
        name: "Sector 35, Chandigarh 160022",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Showing packed orders at restaurants within 5 km of here.",
      ),
    ).toBeInTheDocument();
    expect(
      JSON.parse(localStorage.getItem("qs.rider.spot") ?? "{}"),
    ).toMatchObject({ label: "Sector 35, Chandigarh 160022", gps: false });
  });

  it("tells the rider their location is being shared, and labels a chosen area as such", async () => {
    localStorage.setItem(
      "qs.rider.spot",
      JSON.stringify({
        lat: 30.723,
        lng: 76.7595,
        label: "Sector 35, Chandigarh",
        gps: false,
      }),
    );
    const api = fakeApi((url) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me") return { body: day() };
      if (url.pathname === "/api/v1/rider/nearby") return { body: BOARD() };
      if (url.pathname === "/api/v1/rider/location")
        return {
          body: {
            user_id: "d1",
            is_online: true,
            vehicle: "BIKE",
            max_orders: 2,
            last_seen_at: null,
          },
        };
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    expect(
      await screen.findByText(
        /Location shared with QuickServe while you're online or delivering/,
      ),
    ).toBeInTheDocument();
    expect(await screen.findByText(/last sent \d+s ago/)).toBeInTheDocument();
    expect(
      api.calls.find((c) => c.path.endsWith("/rider/location"))?.body,
    ).toEqual({ lat: 30.723, lng: 76.7595, source: "MANUAL" });
    // ...and that the app is open, so an offer isn't handed to someone else.
    expect(
      api.calls.some((c) => c.path.endsWith("/rider/heartbeat")),
    ).toBe(true);
  });

  it("lists nearby trips by restaurant, without addresses, and takes one", async () => {
    let taken = false;
    const api = fakeApi((url, request) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me")
        return { body: day({ active: taken ? [stop({})] : [] }) };
      if (url.pathname === "/api/v1/rider/nearby")
        return { body: BOARD(RESTAURANTS) };
      if (
        url.pathname === "/api/v1/rider/batches/b2/take" &&
        request.method === "POST"
      ) {
        taken = true;
        return { body: day({ active: [stop({})] }) };
      }
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    expect(
      await screen.findByRole("heading", { name: "Marwar Rasoi" }),
    ).toBeInTheDocument();
    expect(screen.getByText("1.2 km away")).toBeInTheDocument();
    expect(screen.getByText("3 trips")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Pal Dhaba" }),
    ).toBeInTheDocument();
    expect(screen.getByText("2 orders, one trip")).toBeInTheDocument();
    expect(screen.queryByText(/House 12/)).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Too many orders for your bag" }),
    ).toBeDisabled();
    const takes = screen.getAllByRole("button", { name: "Take this trip" });
    await userEvent.click(takes[1]!);
    expect(
      api.calls.some(
        (c) =>
          c.method === "POST" && c.path === "/api/v1/rider/batches/b2/take",
      ),
    ).toBe(true);
    expect(
      await screen.findByRole("button", { name: "I've picked it up" }),
    ).toBeInTheDocument();
  });

  it("says so when another rider took the trip first", async () => {
    fakeApi((url, request) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me") return { body: day() };
      if (url.pathname === "/api/v1/rider/nearby")
        return { body: BOARD(RESTAURANTS) };
      if (
        url.pathname === "/api/v1/rider/batches/b1/take" &&
        request.method === "POST"
      )
        return {
          status: 409,
          body: { detail: "Another rider has just taken this one" },
        };
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    await userEvent.click(
      (await screen.findAllByRole("button", { name: "Take this trip" }))[0]!,
    );
    expect(
      await screen.findByText("Another rider has just taken this one"),
    ).toBeInTheDocument();
  });

  it('shows packed orders at once, and "Take now" takes them', async () => {
    let taken = false;
    const api = fakeApi((url, request) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me")
        return { body: day({ active: taken ? [stop({})] : [] }) };
      if (url.pathname === "/api/v1/rider/nearby")
        return {
          body: BOARD([
            {
              restaurant_id: "r9",
              name: "Dosa Junction",
              address: "Sector 8",
              latitude: "30.74",
              longitude: "76.79",
              distance_km: "2.1",
              batches: [],
              waiting: {
                order_count: 1,
                item_count: 2,
                total_distance_km: "1.6",
                rider_pay: "28.00",
                ready_since: new Date().toISOString(),
              },
            },
          ]),
        };
      if (
        url.pathname === "/api/v1/rider/restaurants/r9/take-ready" &&
        request.method === "POST"
      ) {
        taken = true;
        return { body: day({ active: [stop({})] }) };
      }
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    expect(await screen.findByText("1 order ready now")).toBeInTheDocument();
    expect(screen.getByText("1 trip")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Take now" }));
    expect(
      api.calls.some(
        (c) =>
          c.method === "POST" &&
          c.path === "/api/v1/rider/restaurants/r9/take-ready",
      ),
    ).toBe(true);
    expect(
      await screen.findByRole("button", { name: "I've picked it up" }),
    ).toBeInTheDocument();
  });

  it("says when packed orders are waiting outside the range", async () => {
    fakeApi((url) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me") return { body: day() };
      if (url.pathname === "/api/v1/rider/nearby")
        return { body: BOARD([], 2) };
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    expect(
      await screen.findByText(
        /2 packed orders are waiting further away \(the nearest 7.2 km from you\)/,
      ),
    ).toBeInTheDocument();
  });

  it("shows an empty board while nothing is packed nearby", async () => {
    fakeApi((url) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me") return { body: day() };
      if (url.pathname === "/api/v1/rider/nearby") return { body: BOARD() };
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    expect(
      await screen.findByText(/No packed orders within 5 km right now/),
    ).toBeInTheDocument();
    expect(screen.getByText("None yet")).toBeInTheDocument();
  });

  it("shows a two-order offer without addresses, with a countdown, and accepts it", async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me")
        return { body: day({ offer: OFFER }) };
      if (url.pathname === "/api/v1/rider/nearby") return { body: BOARD() };
      if (
        url.pathname === "/api/v1/rider/offers/a1/accept" &&
        request.method === "POST"
      )
        return { status: 409, body: { detail: "This offer has expired" } };
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    expect(await screen.findByText("New trip · 2 orders")).toBeInTheDocument();
    expect(
      screen.getByText(/You see the addresses after you accept/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/House 12/)).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: /^Accept · 0:[34]\d$/ }),
    );
    expect(
      await screen.findByText("This offer has expired"),
    ).toBeInTheDocument();
    expect(
      api.calls.some((c) => c.path === "/api/v1/rider/offers/a1/accept"),
    ).toBe(true);
  });

  it("can't pick up before the food is ready", async () => {
    fakeApi((url) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me")
        return { body: day({ active: [stop({ status: "PREPARING" })] }) };
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    expect(
      await screen.findByRole("button", { name: "I've picked it up" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("link", { name: "Directions to the restaurant" }),
    ).toHaveAttribute(
      "href",
      "https://www.google.com/maps/dir/?api=1&destination=30.727%2C76.793",
    );
  });

  it("picks up both orders of a batch with one tap, then delivers them stop by stop", async () => {
    let pickedUp = false;
    const api = fakeApi((url, request) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me") {
        const status = pickedUp ? "OUT_FOR_DELIVERY" : "READY";
        return {
          body: day({
            active: [
              stop({ status }),
              stop({
                id: "o2",
                sequence: 2,
                status,
                delivery_address: "House 40, Sector 22-C",
              }),
            ],
          }),
        };
      }
      if (url.pathname.endsWith("/status") && request.method === "PATCH") {
        pickedUp = true;
        return { body: {} };
      }
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    expect(
      await screen.findByText("Both orders are packed and waiting."),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "I've picked up both" }),
    );
    expect(
      await screen.findByText("Stop 1 of 2: deliver to"),
    ).toBeInTheDocument();
    expect(screen.getByText("House 12, Sector 22-B")).toBeInTheDocument();
    const patches = api.calls.filter((c) => c.method === "PATCH");
    expect(patches.map((c) => c.path)).toEqual([
      "/api/v1/orders/o1/status",
      "/api/v1/orders/o2/status",
    ]);
    expect(
      patches.every(
        (c) => (c.body as { status: string }).status === "OUT_FOR_DELIVERY",
      ),
    ).toBe(true);
  });

  it("takes only digits for the delivery code and sends it with DELIVERED", async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me")
        return {
          body: day({ active: [stop({ status: "OUT_FOR_DELIVERY" })] }),
        };
      if (
        url.pathname === "/api/v1/orders/o1/status" &&
        request.method === "PATCH"
      )
        return {
          status: 422,
          body: { detail: "That code is wrong. 4 tries left." },
        };
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderHome /> }]);
    const input = await screen.findByLabelText(
      "Customer's 4-digit delivery code",
    );
    await userEvent.type(input, "7a8-34");
    expect(input).toHaveValue("7834");
    await userEvent.click(
      screen.getByRole("button", { name: "Mark delivered" }),
    );
    expect(
      await screen.findByText("That code is wrong. 4 tries left."),
    ).toBeInTheDocument();
    expect(api.calls.find((c) => c.method === "PATCH")?.body).toEqual({
      status: "DELIVERED",
      delivery_code: "7834",
    });
  });
});

describe("Customer order page", () => {
  it("shows the delivery code and who is delivering", async () => {
    fakeApi((url) => {
      if (url.pathname === "/api/v1/users/me")
        return {
          body: { id: "c1", name: "Asha", email: "a@x.dev", role: "CUSTOMER" },
        };
      if (url.pathname === "/api/v1/orders/o1/timeline") return { body: [] };
      if (url.pathname === "/api/v1/orders/o1")
        return {
          body: {
            id: "o1",
            customer_id: "c1",
            restaurant_id: "r1",
            status: "PREPARING",
            delivery_address: "House 12",
            item_total: "260.00",
            packaging_charge: "10.00",
            delivery_fee: "30.00",
            platform_fee: "10.00",
            small_order_fee: "0.00",
            surge_fee: "0.00",
            surge_reasons: null,
            discount: "0.00",
            coupon_code: null,
            gst_food: "13.50",
            gst_fees: "7.20",
            grand_total: "330.70",
            distance_km: "2.0",
            pay_by: new Date().toISOString(),
            paid_at: new Date().toISOString(),
            accept_by: null,
            cancel_reason: null,
            created_at: new Date().toISOString(),
            items: [],
            slot_start: null,
            slot_end: null,
            is_asap: true,
            rider_name: "Demo Rider",
            delivery_code: "7834",
          },
        };
      return undefined;
    });
    renderAt("/orders/o1", [{ path: "/orders/:id", element: <OrderPage /> }]);
    expect(
      await screen.findByLabelText("Delivery code 7 8 3 4"),
    ).toHaveTextContent("7834");
    expect(
      screen.getByText(/Demo Rider is delivering your order/),
    ).toBeInTheDocument();
  });
});

describe("Rider help", () => {
  it("is in the rider app's header and lists questions about the rider's own work", async () => {
    const { RiderApp } = await import("./RiderApp");
    fakeApi((url) => {
      if (url.pathname === "/api/v1/users/me") return { body: RIDER };
      if (url.pathname === "/api/v1/rider/me") return { body: day() };
      if (url.pathname === "/api/v1/ai/status")
        return {
          body: {
            configured: true,
            provider: "api.groq.com",
            model: "m",
            assistants: [
              {
                id: "rider_help",
                title: "Rider help",
                description: "",
                suggestions: [
                  { topic: "Right now", questions: ["What should I do next?", "Why am I not getting orders?"] },
                  { topic: "Pay", questions: ["What did I earn today?"] },
                ],
              },
            ],
          },
        };
      return undefined;
    });
    renderAt("/rider", [{ path: "/rider", element: <RiderApp />, children: [{ path: "", element: <RiderHome /> }] }]);
    await userEvent.click(await screen.findByRole("button", { name: "Ask for help" }));
    expect(await screen.findByRole("heading", { name: "Rider help" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Why am I not getting orders?" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "What did I earn today?" })).toBeInTheDocument();
  });
});
