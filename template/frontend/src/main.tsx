import {
  MutationCache,
  QueryCache,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query"
import { createRouter, RouterProvider } from "@tanstack/react-router"
import { AxiosError } from "axios"
import { StrictMode } from "react"
import ReactDOM from "react-dom/client"
import { AuthService } from "./client"
import { client } from "./client/client.gen"
import { ThemeProvider } from "./components/theme-provider"
import { Toaster } from "./components/ui/sonner"
import { currentLanguage } from "./i18n"
import { API_URL, presentsCredential } from "./lib/api"
import { renewalEndsSession, renewOnce } from "./lib/renewal"
import { clearOnAccountChange, session, withOrganization } from "./lib/session"
import "./index.css"
import "./brand.css"
import { routeTree } from "./routeTree.gen"

// Keelstone: the session travels in HttpOnly cookies (src/lib/session.ts), sent with every
// request to the API's origin.
client.setConfig({
  baseURL: API_URL,
  withCredentials: true,
})

// Keelstone: every request carries its organization (the backend checks the membership): the
// one it captured with onOrganization, otherwise the active one; and the language of the
// interface (used when the user has no saved preference).
client.instance.interceptors.request.use((config) => {
  withOrganization(config)
  config.headers.set("Accept-Language", currentLanguage())
  return config
})

// Keelstone: an expired access token is renewed once from the refresh cookie, and the request is
// sent again; when the API refuses the renewal the session is over. One renewal serves concurrent requests.
let renewal: Promise<unknown> | null = null
client.instance.interceptors.response.use(undefined, async (error) => {
  const request = error.config
  const renewable =
    error instanceof AxiosError &&
    error.response?.status === 401 &&
    request &&
    !request._renewed &&
    !request.sessionRenewal &&
    !presentsCredential(request.url) &&
    session.isSignedIn()
  if (!renewable) return Promise.reject(error)
  // Marked, not recognised by its address: a refused renewal must never wait for itself. The
  // tabs of the browser take turns (src/lib/renewal.ts).
  renewal ??= renewOnce(
    (signal) => AuthService.refreshSession({ sessionRenewal: true, signal }),
    { since: Date.now(), locks: navigator.locks, storage: localStorage },
  ).finally(() => {
    renewal = null
  })
  try {
    await renewal
  } catch (renewalError) {
    // A refused renewal (401) ends the session; any other failure only fails this request.
    return Promise.reject(
      renewalEndsSession(renewalError) ? error : renewalError,
    )
  }
  request._renewed = true
  return client.instance.request(request)
})

// Only 401 ends the session. A 403 is a missing role or scope in the active organization
// (upstream signed the user out on 403 too). Upstream also ended it on the 401 of a wrong
// password or an expired link, reloading the page before its message could be read.
const handleApiError = (error: Error) => {
  if (
    error instanceof AxiosError &&
    error.response?.status === 401 &&
    !presentsCredential(error.config?.url)
  ) {
    session.signOut()
    window.location.href = "/login"
  }
}
const queryClient = new QueryClient({
  queryCache: new QueryCache({
    onError: handleApiError,
  }),
  mutationCache: new MutationCache({
    onError: handleApiError,
  }),
})

// Keelstone: a sign-in or sign-out in another tab empties this tab's cache (src/lib/session.ts).
clearOnAccountChange(queryClient)

document.documentElement.lang = currentLanguage()

const router = createRouter({ routeTree })
declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router
  }
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ThemeProvider defaultTheme="dark" storageKey="vite-ui-theme">
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
        <Toaster richColors closeButton />
      </QueryClientProvider>
    </ThemeProvider>
  </StrictMode>,
)
