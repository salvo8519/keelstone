// Keelstone: create an API key for the active organization, with an expiry chosen from the
// presets of the key policy or as a custom date (ExpiryField).
import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Plus } from "lucide-react"
import { useState } from "react"
import { useForm } from "react-hook-form"
import { z } from "zod"

import { type ApiKeyCreate, ApiKeysService } from "@/client"
import ExpiryField from "@/components/ApiKeys/ExpiryField"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form"
import { Input } from "@/components/ui/input"
import { LoadingButton } from "@/components/ui/loading-button"
import useCustomToast from "@/hooks/useCustomToast"
import { t } from "@/i18n"
import { defaultExpiryChoice, resolveExpiry } from "@/lib/periods"
import { onOrganization } from "@/lib/session"
import { handleError } from "@/utils"
import { useApiKeyPolicy } from "./policy"

const formSchema = z.object({
  name: z
    .string()
    .min(1, { message: t("Name is required") })
    .max(100),
  scopes: z
    .array(z.string())
    .min(1, { message: t("Choose at least one scope") }),
})

type FormData = z.infer<typeof formSchema>

export const apiKeysQueryKey = ["api-keys"]

const CreateApiKey = ({
  organizationId,
  onCreated,
}: {
  /** The organization of the page: the key is created for it, even during a switch. */
  organizationId: string | null
  onCreated: (token: string) => void
}) => {
  const [isOpen, setIsOpen] = useState(false)
  // The expiry: null until the person chooses, then the default of the policy applies.
  const [expiry, setExpiry] = useState<string | null>(null)
  const [customDate, setCustomDate] = useState("")
  const [openedAt, setOpenedAt] = useState(() => Date.now())
  const { data: policy } = useApiKeyPolicy(organizationId)
  const choice = expiry ?? (policy ? defaultExpiryChoice(policy) : "")
  const queryClient = useQueryClient()
  const { showErrorToast } = useCustomToast()
  const { data: scopes } = useQuery({
    queryKey: ["api-key-scopes"],
    queryFn: async () => (await ApiKeysService.listScopes()).data,
  })

  const form = useForm<FormData>({
    resolver: zodResolver(formSchema),
    defaultValues: { name: "", scopes: [] },
  })

  const mutation = useMutation({
    mutationFn: (body: ApiKeyCreate) =>
      ApiKeysService.createApiKey({ ...onOrganization(organizationId), body }),
    onSuccess: (response) => {
      form.reset()
      setExpiry(null)
      setCustomDate("")
      setIsOpen(false)
      onCreated(response.data.token)
    },
    onError: handleError.bind(showErrorToast),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: apiKeysQueryKey }),
  })

  const onSubmit = ({ name, scopes: chosen }: FormData) => {
    if (!policy) return
    const resolved = resolveExpiry(choice, customDate, policy, Date.now())
    if (!("expiresAt" in resolved)) return
    mutation.mutate({
      name,
      scopes: chosen,
      expires_at: resolved.expiresAt?.toISOString() ?? null,
    })
  }

  const onOpenChange = (open: boolean) => {
    if (open) setOpenedAt(Date.now())
    setIsOpen(open)
  }

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogTrigger asChild>
        <Button className="my-4">
          <Plus className="mr-2" />
          {t("New API key")}
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{t("New API key")}</DialogTitle>
          <DialogDescription>
            {t("The key acts on the active organization, within its scopes.")}
          </DialogDescription>
        </DialogHeader>
        <Form {...form}>
          <form onSubmit={form.handleSubmit(onSubmit)}>
            <div className="grid gap-4 py-4">
              <FormField
                control={form.control}
                name="name"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>{t("Name")}</FormLabel>
                    <FormControl>
                      <Input placeholder={t("CI pipeline")} {...field} />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />
              <FormField
                control={form.control}
                name="scopes"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>{t("Scopes")}</FormLabel>
                    {(scopes ?? []).map((scope) => (
                      <div
                        key={scope.name}
                        className="flex items-center gap-2 text-sm"
                      >
                        <Checkbox
                          id={`scope-${scope.name}`}
                          checked={field.value.includes(scope.name)}
                          onCheckedChange={(checked) =>
                            field.onChange(
                              checked
                                ? [...field.value, scope.name]
                                : field.value.filter((s) => s !== scope.name),
                            )
                          }
                        />
                        <label
                          htmlFor={`scope-${scope.name}`}
                          className="font-mono"
                        >
                          {scope.name}
                        </label>
                        <span className="text-muted-foreground">
                          {scope.description}
                        </span>
                      </div>
                    ))}
                    <FormMessage />
                  </FormItem>
                )}
              />
              {policy && (
                <ExpiryField
                  id="new-key-expiry"
                  policy={policy}
                  choice={choice}
                  onChoice={setExpiry}
                  customDate={customDate}
                  onCustomDate={setCustomDate}
                  now={openedAt}
                />
              )}
            </div>
            <DialogFooter>
              <DialogClose asChild>
                <Button variant="outline" disabled={mutation.isPending}>
                  {t("Cancel")}
                </Button>
              </DialogClose>
              <LoadingButton
                type="submit"
                loading={mutation.isPending}
                disabled={!policy}
              >
                {t("Create")}
              </LoadingButton>
            </DialogFooter>
          </form>
        </Form>
      </DialogContent>
    </Dialog>
  )
}

export default CreateApiKey
