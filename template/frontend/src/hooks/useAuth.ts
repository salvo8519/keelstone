import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useNavigate } from "@tanstack/react-router"

import {
  type Body_auth_login as AccessToken,
  AuthService,
  type UserMe,
  type UserRegister,
  UsersService,
} from "@/client"
import { currentLanguage, isSupported, setLanguage, t } from "@/i18n"
import { pendingLink } from "@/lib/links"
import { session } from "@/lib/session"
import { handleError } from "@/utils"
import useCustomToast from "./useCustomToast"

const isLoggedIn = () => {
  return session.isSignedIn()
}

// Keelstone: completes a sign-in (password, single sign-on or a link sent by e-mail) once the
// API has set the session cookies. Returns true when the user's saved language differs from the
// interface's; the page is then reloaded in it. A sign-in starts from a clean session: a link
// can be followed while another account is signed in, whose active organization must not be
// sent on behalf of the new one.
const completeSignIn = async (): Promise<boolean> => {
  session.signOut()
  session.markSignedIn()
  const { locale } = (await UsersService.readCurrentUser()).data
  if (isSupported(locale) && locale !== currentLanguage()) {
    setLanguage(locale, { reload: false })
    return true
  }
  return false
}

// Keelstone: ends the browser's session before another sign-in replaces it. The API revokes the
// refresh token of its cookie (sent only to /auth/session) and removes the cookies; the new
// sign-in would otherwise only overwrite them, leaving the previous session valid until it
// expires. Nothing to do when there is no session; a failure still clears the local state.
// The end of a session (a sign-out, a switch of account) also forgets a link kept for the
// sign-in (lib/links.ts), so that whoever uses the browser next does not find it; a sign-in
// that starts without a session is the round trip the link was kept for.
const endBrowserSession = async () => {
  if (session.isSignedIn()) pendingLink.clear()
  await AuthService.endSession().catch(() => undefined)
  session.signOut()
}

// Keelstone: after a sign-in, the application opens, or the page of the link that sent the user
// to sign in (an invitation, lib/links.ts); a full load when the language changed, so that
// every text is read again in it (src/i18n.ts).
const openApplication = (
  languageChanged: boolean,
  navigate: ReturnType<typeof useNavigate>,
) => {
  const next = pendingLink.get()?.path ?? "/"
  if (languageChanged) window.location.assign(next)
  else navigate({ href: next })
}

const useAuth = () => {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { showErrorToast, showSuccessToast } = useCustomToast()

  const { data: user } = useQuery<UserMe | null, Error>({
    queryKey: ["currentUser"],
    queryFn: async () => (await UsersService.readCurrentUser()).data,
    enabled: isLoggedIn(),
  })

  // Keelstone: the API answers a registration the same way whether or not the address already
  // has an account (its owner is told by e-mail), so the page says both.
  const signUpMutation = useMutation({
    mutationFn: (data: UserRegister) => AuthService.register({ body: data }),
    onSuccess: () => {
      showSuccessToast(
        t(
          "Registration received. If the address is new, you can sign in now; otherwise check your e-mail.",
        ),
      )
      navigate({ to: "/login" })
    },
    onError: handleError.bind(showErrorToast),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["users"] })
    },
  })

  const login = async (data: AccessToken): Promise<boolean> => {
    await endBrowserSession()
    // The API sets the session cookies; a browser receives no token in the body.
    await AuthService.login({ body: data })
    return completeSignIn()
  }

  const loginMutation = useMutation({
    mutationFn: login,
    onSuccess: (languageChanged) => openApplication(languageChanged, navigate),
    onError: handleError.bind(showErrorToast),
  })

  const logout = async () => {
    await endBrowserSession()
    queryClient.clear()
    navigate({ to: "/login" })
  }

  return {
    signUpMutation,
    loginMutation,
    logout,
    user,
  }
}

export { completeSignIn, endBrowserSession, isLoggedIn, openApplication }
export default useAuth
