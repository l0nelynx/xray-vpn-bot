import { useEffect, useState, type Dispatch, type FormEvent, type SetStateAction } from "react";
import { toast } from "sonner";
import { Card, CardContent, CardHeader, CardTitle } from "@xray/ui/components/card";
import { Button } from "@xray/ui/components/button";
import { Input } from "@xray/ui/components/input";
import { Textarea } from "@xray/ui/components/textarea";
import { Label } from "@xray/ui/components/label";
import { Badge } from "@xray/ui/components/badge";
import { Switch } from "@xray/ui/components/switch";
import { Spinner } from "@xray/ui/components/spinner";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@xray/ui/components/tabs";
import { ApiError, api } from "../api/client";

interface FeatureFlags {
  legacy_bot_constructor: boolean;
}

interface Maintenance {
  enabled: boolean;
  title: string;
  text: string;
}

interface RuntimeResponse {
  maintenance: Maintenance;
  values: Record<string, unknown>;
  sources: Record<string, string>;
}

interface BrandingSettings {
  branding_name: string;
  branding_logo_url: string;
  has_custom_logo: boolean;
  updated_at: string | null;
}

interface ProviderFieldMeta {
  name: string;
  secret: boolean;
}

interface ProviderState {
  provider: string;
  enabled: boolean;
  managed: boolean;
  source: string;
  fields: Record<string, unknown>;
  field_meta: ProviderFieldMeta[];
  updated_at?: string | null;
}

const PROVIDER_LABELS: Record<string, string> = {
  ga4: "Google Analytics 4",
  heleket: "Heleket",
};

const INTEGRATION_FIELD_LABELS: Record<string, string> = {
  ga4_measurement_id: "Measurement ID",
  ga4_api_secret: "API secret",
  heleket_merchant_id: "Merchant ID",
  heleket_api_key: "Payment API key",
  heleket_api_url: "API gateway URL",
  heleket_webhook: "Webhook URL",
};

const RUNTIME_CORE: Record<string, string> = {
  news_id: "News channel ID",
  news_url: "News URL",
  support_bot_id: "Support contact",
  agreement_url: "Agreement URL",
  policy_url: "Privacy policy URL",
  logs_id: "Logs chat ID",
  web_id: "Web portal chat ID",
  admin_logs_length: "Admin logs length",
  free_days: "Free plan days",
  free_traffic: "Free plan traffic (GB)",
};

const RUNTIME_REMNAWAVE: Record<string, string> = {
  rw_free_id: "FREE squad UUID",
  rw_pro_id: "PRO squad UUID",
  rw_ext_free_id: "External FREE squad UUID",
  rw_ext_pro_id: "External PRO squad UUID",
  subscription_url: "Subscription base URL",
};

const RUNTIME_EMAIL: Record<string, string> = {
  smtp_host: "SMTP host",
  smtp_port: "SMTP port",
  smtp_user: "SMTP user",
  smtp_from: "SMTP from",
  smtp_use_tls: "SMTP use TLS (465)",
  email_code_ttl: "Email code TTL (sec)",
  email_code_max_attempts: "Email code max attempts",
};

const RUNTIME_ANDROID: Record<string, string> = {
  android_access_ttl: "Access token TTL (sec)",
  android_refresh_ttl: "Refresh token TTL (sec)",
  android_jwt_issuer: "JWT issuer",
};

const RUNTIME_STORE: Record<string, string> = {
  store_url: "Store API URL",
};

const RUNTIME_WEB: Record<string, string> = {
  web_allowed_origins: "Allowed origins (comma or JSON list)",
};

const RUNTIME_PUSH: Record<string, string> = {
  fcm_project_id: "FCM project ID",
  google_play_package_name: "Google Play package name",
};

const ALL_RUNTIME_LABELS: Record<string, string> = {
  ...RUNTIME_CORE,
  ...RUNTIME_REMNAWAVE,
  ...RUNTIME_EMAIL,
  ...RUNTIME_ANDROID,
  ...RUNTIME_STORE,
  ...RUNTIME_WEB,
  ...RUNTIME_PUSH,
};

const NUMERIC_KEYS = new Set([
  "free_days",
  "free_traffic",
  "admin_logs_length",
  "news_id",
  "logs_id",
  "web_id",
  "smtp_port",
  "email_code_ttl",
  "email_code_max_attempts",
  "android_access_ttl",
  "android_refresh_ttl",
]);

const BOOL_KEYS = new Set(["smtp_use_tls"]);

const INTEGRATION_TABS: { id: string; label: string; providers: string[]; runtime: Record<string, string> }[] = [
  { id: "analytics", label: "Analytics", providers: ["ga4"], runtime: {} },
  { id: "email", label: "Email", providers: ["smtp"], runtime: RUNTIME_EMAIL },
  { id: "android", label: "Android", providers: ["android"], runtime: RUNTIME_ANDROID },
  { id: "store", label: "Store", providers: ["store"], runtime: RUNTIME_STORE },
  { id: "web", label: "Web", providers: ["web"], runtime: RUNTIME_WEB },
  { id: "push", label: "Push / Play", providers: ["fcm", "google_play"], runtime: RUNTIME_PUSH },
];

type BadgeVariant = "default" | "secondary" | "destructive" | "outline" | "success" | "warning";

function sourceBadge(source: string) {
  const variant: BadgeVariant =
    source === "dashboard" ? "success" : source === "yaml" ? "warning" : "outline";
  return <Badge variant={variant}>{source}</Badge>;
}

interface ProviderForm {
  enabled: boolean;
  fields: Record<string, string>;
}

function formatRuntimeValue(key: string, v: unknown): string {
  if (v == null) return "";
  if (BOOL_KEYS.has(key)) return v ? "true" : "false";
  if (key === "web_allowed_origins") {
    if (Array.isArray(v)) return v.join(", ");
    return String(v);
  }
  return String(v);
}

function parseRuntimeValue(key: string, raw: string): unknown {
  if (NUMERIC_KEYS.has(key)) return raw === "" ? null : Number(raw);
  if (BOOL_KEYS.has(key)) {
    const s = raw.trim().toLowerCase();
    return s === "1" || s === "true" || s === "yes" || s === "on";
  }
  if (key === "web_allowed_origins") {
    const trimmed = raw.trim();
    if (!trimmed) return [];
    if (trimmed.startsWith("[")) {
      try {
        const parsed = JSON.parse(trimmed);
        if (Array.isArray(parsed)) return parsed.map(String);
      } catch {
        /* fall through */
      }
    }
    return trimmed.split(",").map((s) => s.trim()).filter(Boolean);
  }
  return raw;
}

function RuntimeFields({
  labels,
  runtime,
  runtimeValues,
  setRuntimeValues,
}: {
  labels: Record<string, string>;
  runtime: RuntimeResponse;
  runtimeValues: Record<string, string>;
  setRuntimeValues: Dispatch<SetStateAction<Record<string, string>>>;
}) {
  return (
    <>
      {Object.entries(labels).map(([key, label]) => (
        <div key={key} className="space-y-1.5">
          <Label className="flex items-center gap-2">
            {label}
            {sourceBadge(runtime.sources[key] || "default")}
          </Label>
          <Input
            type={NUMERIC_KEYS.has(key) ? "number" : "text"}
            value={runtimeValues[key] ?? ""}
            onChange={(e) => setRuntimeValues((prev) => ({ ...prev, [key]: e.target.value }))}
          />
        </div>
      ))}
    </>
  );
}

function SmtpTestCard({ saving }: { saving: boolean }) {
  const [recipient, setRecipient] = useState("");
  const [sending, setSending] = useState(false);

  async function sendTest(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (sending || saving) return;
    const address = recipient.trim();
    setSending(true);
    try {
      await api.post<void>("/settings/integrations/smtp/test", { recipient: address });
      toast.success(`SMTP server accepted the test email for ${address}.`);
    } catch (error) {
      toast.error(error instanceof ApiError ? error.detail : "Failed to send test email.");
    } finally {
      setSending(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm">Test SMTP</CardTitle>
      </CardHeader>
      <CardContent>
        <form className="space-y-3" onSubmit={sendTest}>
          <p className="text-sm text-muted-foreground">Send a test email using the saved SMTP settings.</p>
          <div className="space-y-1.5">
            <Label htmlFor="smtp-test-recipient">Recipient email</Label>
            <Input id="smtp-test-recipient" type="email" required value={recipient}
              onChange={(event) => setRecipient(event.target.value)} disabled={sending} />
          </div>
          <Button type="submit" disabled={saving || sending || !recipient.trim()}>
            {sending ? "Sending…" : "Send test email"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

function IntegrationCards({
  providers,
  forms,
  setForms,
  saving,
  onSave,
}: {
  providers: ProviderState[];
  forms: Record<string, ProviderForm>;
  setForms: Dispatch<SetStateAction<Record<string, ProviderForm>>>;
  saving: boolean;
  onSave: (p: ProviderState) => void;
}) {
  if (!providers.length) return null;
  return (
    <div className="space-y-4">
      {providers.map((p) => {
        const pf = forms[p.provider] ?? { enabled: p.enabled, fields: {} };
        return (
          <Card key={p.provider}>
            <CardHeader className="flex-row items-center justify-between space-y-0 pb-2">
              <CardTitle className="flex items-center gap-2 text-sm">
                {PROVIDER_LABELS[p.provider] ?? p.provider}
                {sourceBadge(p.source)}
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              {p.provider === "heleket" && (
                <p className="text-sm text-muted-foreground">
                  Prices are set in USD; customers pay in cryptocurrency. Enter your Merchant ID
                  and Payment API key from Heleket, then set the public webhook URL to
                  https://your-domain/bot/heleket_webhook. API gateway URL defaults to
                  https://api.heleket.com; enter the base URL without /v1/payment.
                  Leave it blank to use the default. These settings are optional for service
                  startup and apply automatically after saving.
                </p>
              )}
              {p.provider === "ga4" && (
                <p className="text-sm text-muted-foreground">
                  Send confirmed web purchases to the same GA4 stream as your portal.
                  Create the API secret in Google Analytics → Admin → Data streams → your web stream
                  → Measurement Protocol API secrets. Changes apply automatically.
                </p>
              )}
              <div className="flex items-center gap-2">
                <Switch
                  id={`${p.provider}-enabled`}
                  checked={pf.enabled}
                  onCheckedChange={(v: boolean) =>
                    setForms((prev) => ({
                      ...prev,
                      [p.provider]: { ...pf, enabled: v },
                    }))
                  }
                />
                <Label htmlFor={`${p.provider}-enabled`}>Enabled</Label>
              </div>
              {p.field_meta.map((f) => (
                <div key={f.name} className="space-y-1.5">
                  <Label htmlFor={`${p.provider}-${f.name}`}>
                    {INTEGRATION_FIELD_LABELS[f.name] ?? f.name}
                  </Label>
                  {f.name === "ga4_api_secret" && (
                    <p className="text-xs text-muted-foreground" role="status">
                      {p.fields[f.name] ? "API secret is set" : "API secret is not set"}
                    </p>
                  )}
                  {f.name.endsWith("_sa_json") || f.name.includes("sa_json") ? (
                    <Textarea
                      id={`${p.provider}-${f.name}`}
                      rows={4}
                      placeholder={f.secret ? "paste JSON or leave blank to keep" : undefined}
                      value={pf.fields[f.name] ?? ""}
                      onChange={(e) =>
                        setForms((prev) => ({
                          ...prev,
                          [p.provider]: {
                            ...pf,
                            fields: { ...pf.fields, [f.name]: e.target.value },
                          },
                        }))
                      }
                    />
                  ) : (
                    <Input
                      id={`${p.provider}-${f.name}`}
                      type={f.secret ? "password" : "text"}
                      autoComplete={f.secret ? "new-password" : undefined}
                      placeholder={f.secret ? "leave blank to keep" : f.name === "heleket_api_url" ? "https://api.heleket.com" : f.name === "ga4_measurement_id" ? "G-XXXXXXXXXX" : undefined}
                      value={pf.fields[f.name] ?? ""}
                      onChange={(e) =>
                        setForms((prev) => ({
                          ...prev,
                          [p.provider]: {
                            ...pf,
                            fields: { ...pf.fields, [f.name]: e.target.value },
                          },
                        }))
                      }
                    />
                  )}
                </div>
              ))}
              <Button onClick={() => onSave(p)} disabled={saving}>
                Save {PROVIDER_LABELS[p.provider] ?? p.provider}
              </Button>
            </CardContent>
          </Card>
        );
      })}
    </div>
  );
}

export default function WebAppSettingsPage() {
  const [branding, setBranding] = useState<BrandingSettings | null>(null);
  const [brandingName, setBrandingName] = useState("");
  const [brandingLogoUrl, setBrandingLogoUrl] = useState("");
  const [flags, setFlags] = useState<FeatureFlags | null>(null);
  const [runtime, setRuntime] = useState<RuntimeResponse | null>(null);
  const [payments, setPayments] = useState<ProviderState[] | null>(null);
  const [integrations, setIntegrations] = useState<ProviderState[] | null>(null);
  const [saving, setSaving] = useState(false);

  const [maintenance, setMaintenance] = useState<Maintenance>({ enabled: false, title: "", text: "" });
  const [runtimeValues, setRuntimeValues] = useState<Record<string, string>>({});
  const [providerForms, setProviderForms] = useState<Record<string, ProviderForm>>({});
  const [integrationForms, setIntegrationForms] = useState<Record<string, ProviderForm>>({});

  useEffect(() => {
    api
      .get<BrandingSettings>("/settings/branding")
      .then((data) => {
        setBranding(data);
        setBrandingName(data.branding_name);
        setBrandingLogoUrl(data.branding_logo_url);
      })
      .catch(() => toast.error("Failed to load branding"));
    api
      .get<FeatureFlags>("/settings/features")
      .then(setFlags)
      .catch(() => toast.error("Failed to load feature flags"));
    api
      .get<RuntimeResponse>("/settings/runtime")
      .then((data) => {
        setRuntime(data);
        setMaintenance(data.maintenance);
        const values: Record<string, string> = {};
        for (const k of Object.keys(ALL_RUNTIME_LABELS)) {
          values[k] = formatRuntimeValue(k, data.values[k]);
        }
        setRuntimeValues(values);
      })
      .catch(() => toast.error("Failed to load runtime settings"));
    api
      .get<{ providers: ProviderState[] }>("/settings/payments")
      .then((data) => {
        setPayments(data.providers);
        const forms: Record<string, ProviderForm> = {};
        for (const p of data.providers) {
          const fields: Record<string, string> = {};
          for (const f of p.field_meta) {
            const v = p.fields[f.name];
            fields[f.name] = f.secret ? "" : v == null ? "" : String(v);
          }
          forms[p.provider] = { enabled: p.enabled, fields };
        }
        setProviderForms(forms);
      })
      .catch(() => toast.error("Failed to load payment integrations"));
    api
      .get<{ providers: ProviderState[] }>("/settings/integrations")
      .then((data) => {
        setIntegrations(data.providers);
        const forms: Record<string, ProviderForm> = {};
        for (const p of data.providers) {
          const fields: Record<string, string> = {};
          for (const f of p.field_meta) {
            const v = p.fields[f.name];
            fields[f.name] = f.secret ? "" : v == null ? "" : String(v);
          }
          forms[p.provider] = { enabled: p.enabled, fields };
        }
        setIntegrationForms(forms);
      })
      .catch(() => toast.error("Failed to load service integrations"));
  }, []);

  async function saveBranding() {
    const name = brandingName.trim();
    if (!name) {
      toast.error("Brand name is required");
      return;
    }
    setSaving(true);
    try {
      const updated = await api.put<BrandingSettings>("/settings/branding", {
        branding_name: name,
        branding_logo_url: brandingLogoUrl.trim() || null,
      });
      setBranding(updated);
      setBrandingName(updated.branding_name);
      setBrandingLogoUrl(updated.branding_logo_url);
      window.dispatchEvent(new Event("branding-updated"));
      toast.success("Branding saved");
    } catch (error) {
      toast.error(error instanceof ApiError ? error.detail : "Failed to save branding");
    } finally {
      setSaving(false);
    }
  }

  async function handleToggle(value: boolean) {
    if (!flags) return;
    const updated = { ...flags, legacy_bot_constructor: value };
    setSaving(true);
    try {
      await api.put("/settings/features", updated);
      setFlags(updated);
      toast.success(
        value
          ? "Telegram bot menus enabled. Runtime updates within 5 seconds."
          : "MiniApp mode enabled. Runtime updates within 5 seconds.",
      );
    } catch {
      toast.error("Failed to save settings");
    } finally {
      setSaving(false);
    }
  }

  async function saveRuntime(keys: string[]) {
    setSaving(true);
    try {
      const values = Object.fromEntries(
        keys.map((k) => [k, parseRuntimeValue(k, runtimeValues[k] ?? "")]),
      );
      const payload = {
        maintenance: {
          enabled: !!maintenance.enabled,
          title: maintenance.title || "",
          text: maintenance.text || "",
        },
        values,
      };
      const data = await api.put<RuntimeResponse>("/settings/runtime", payload);
      setRuntime(data);
      setMaintenance(data.maintenance);
      const next: Record<string, string> = {};
      for (const k of Object.keys(ALL_RUNTIME_LABELS)) {
        next[k] = formatRuntimeValue(k, data.values[k]);
      }
      setRuntimeValues(next);
      toast.success("Settings saved (no restart needed)");
    } catch {
      toast.error("Failed to save settings");
    } finally {
      setSaving(false);
    }
  }

  async function saveProvider(provider: ProviderState) {
    const pf = providerForms[provider.provider];
    if (!pf) return;
    setSaving(true);
    try {
      const updated = await api.put<ProviderState>(`/settings/payments/${provider.provider}`, {
        enabled: !!pf.enabled,
        fields: Object.fromEntries(provider.field_meta.map((f) => [f.name, pf.fields[f.name]])),
      });
      setPayments((prev) => (prev || []).map((p) => (p.provider === updated.provider ? updated : p)));
      setProviderForms((prev) => {
        const fields: Record<string, string> = {};
        for (const f of updated.field_meta) {
          const v = updated.fields[f.name];
          fields[f.name] = f.secret ? "" : v == null ? "" : String(v);
        }
        return { ...prev, [updated.provider]: { enabled: updated.enabled, fields } };
      });
      toast.success(`${provider.provider}: saved (Dashboard is now source of truth)`);
    } catch {
      toast.error(`Failed to save ${provider.provider}`);
    } finally {
      setSaving(false);
    }
  }

  async function saveIntegration(provider: ProviderState) {
    const pf = integrationForms[provider.provider];
    if (!pf) return;
    const androidSecret = pf.fields.android_jwt_secret ?? "";
    if (
      provider.provider === "android" &&
      pf.enabled &&
      androidSecret &&
      new TextEncoder().encode(androidSecret).length < 32
    ) {
      toast.error("android_jwt_secret must be at least 32 bytes");
      return;
    }
    setSaving(true);
    try {
      const updated = await api.put<ProviderState>(
        `/settings/integrations/${provider.provider}`,
        {
          enabled: !!pf.enabled,
          fields: Object.fromEntries(provider.field_meta.map((f) => [f.name, pf.fields[f.name]])),
        },
      );
      setIntegrations((prev) =>
        (prev || []).map((p) => (p.provider === updated.provider ? updated : p)),
      );
      setIntegrationForms((prev) => {
        const fields: Record<string, string> = {};
        for (const f of updated.field_meta) {
          const v = updated.fields[f.name];
          fields[f.name] = f.secret ? "" : v == null ? "" : String(v);
        }
        return { ...prev, [updated.provider]: { enabled: updated.enabled, fields } };
      });
      toast.success(`${provider.provider}: saved (Dashboard is now source of truth)`);
    } catch (error) {
      toast.error(
        error instanceof ApiError
          ? error.detail
          : `Failed to save ${provider.provider}`,
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <div>
      <h1 className="text-xl font-semibold text-foreground md:text-2xl">Settings</h1>
      <p className="mb-4 mt-1 text-sm text-muted-foreground">
        Dual-source period: values saved here override <code>config.yml</code>. Until you save, YAML
        remains the fallback.
      </p>

      <Tabs defaultValue="branding">
        <TabsList className="mb-4 flex h-auto flex-wrap gap-1">
          <TabsTrigger value="branding">Branding</TabsTrigger>
          <TabsTrigger value="runtime">Runtime</TabsTrigger>
          <TabsTrigger value="remnawave">Remnawave</TabsTrigger>
          {INTEGRATION_TABS.map((t) => (
            <TabsTrigger key={t.id} value={t.id}>
              {t.label}
            </TabsTrigger>
          ))}
          <TabsTrigger value="payments">Payments</TabsTrigger>
          <TabsTrigger value="flags">Feature flags</TabsTrigger>
        </TabsList>

        <TabsContent value="branding">
          {!branding ? (
            <Spinner className="h-6 w-6" />
          ) : (
            <Card>
              <CardHeader>
                <CardTitle className="text-sm">Dashboard identity</CardTitle>
              </CardHeader>
              <CardContent className="grid gap-6 lg:grid-cols-[220px_minmax(0,1fr)]">
                <div className="flex min-h-52 items-center justify-center rounded-2xl border border-border bg-muted/25 p-8">
                  <div className="text-center">
                    <div className="mx-auto flex h-24 w-24 items-center justify-center overflow-hidden rounded-3xl border border-border bg-background shadow-sm">
                      <img
                        src={
                          brandingLogoUrl.trim() && brandingLogoUrl.trim() !== branding.branding_logo_url
                            ? brandingLogoUrl.trim()
                            : `/bot/dashboard/api/branding/logo?v=${encodeURIComponent(branding.updated_at || "default")}`
                        }
                        alt="Brand logo preview"
                        className="h-full w-full object-contain"
                      />
                    </div>
                    <p className="mt-4 break-words text-base font-semibold">{brandingName || "VPN Admin"}</p>
                    <p className="mt-1 text-xs text-muted-foreground">Logo preview</p>
                  </div>
                </div>
                <div className="space-y-4">
                  <div className="space-y-1.5">
                    <Label htmlFor="branding-name">Brand name</Label>
                    <Input
                      id="branding-name"
                      maxLength={80}
                      value={brandingName}
                      onChange={(event) => setBrandingName(event.target.value)}
                      placeholder="VPN Admin"
                    />
                    <p className="text-xs text-muted-foreground">
                      Used in Dashboard, Login, winner cards and supported client surfaces.
                    </p>
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="branding-logo-url">PNG or SVG logo URL</Label>
                    <Input
                      id="branding-logo-url"
                      type="url"
                      value={brandingLogoUrl}
                      onChange={(event) => setBrandingLogoUrl(event.target.value)}
                      placeholder="https://cdn.example.com/logo.svg"
                    />
                    <p className="text-xs text-muted-foreground">
                      The image is validated and saved as a snapshot. Maximum size: 5 MB.
                    </p>
                  </div>
                  <Button onClick={saveBranding} disabled={saving}>
                    {saving ? "Saving…" : "Save branding"}
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}
        </TabsContent>

        <TabsContent value="runtime">
          {!runtime ? (
            <Spinner className="h-6 w-6" />
          ) : (
            <Card>
              <CardHeader className="flex-row items-center justify-between space-y-0">
                <CardTitle className="text-sm">Runtime &amp; maintenance</CardTitle>
                {sourceBadge(runtime.sources.maintenance || "db")}
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="space-y-1.5">
                  <div className="flex items-center gap-2">
                    <Switch
                      checked={maintenance.enabled}
                      onCheckedChange={(v: boolean) => setMaintenance((m) => ({ ...m, enabled: v }))}
                    />
                    <Label>Maintenance mode</Label>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    Blocks MiniApp/web APIs and the user bot (admin bypass).
                  </p>
                </div>
                <div className="space-y-1.5">
                  <Label>Maintenance title</Label>
                  <Input
                    value={maintenance.title}
                    onChange={(e) => setMaintenance((m) => ({ ...m, title: e.target.value }))}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label>Maintenance text</Label>
                  <Textarea
                    rows={3}
                    value={maintenance.text}
                    onChange={(e) => setMaintenance((m) => ({ ...m, text: e.target.value }))}
                  />
                </div>
                <RuntimeFields
                  labels={RUNTIME_CORE}
                  runtime={runtime}
                  runtimeValues={runtimeValues}
                  setRuntimeValues={setRuntimeValues}
                />
                <Button onClick={() => saveRuntime(Object.keys(RUNTIME_CORE))} disabled={saving}>
                  Save runtime
                </Button>
              </CardContent>
            </Card>
          )}
        </TabsContent>

        <TabsContent value="remnawave">
          {!runtime ? (
            <Spinner className="h-6 w-6" />
          ) : (
            <Card>
              <CardHeader>
                <CardTitle className="text-sm">Remnawave squads</CardTitle>
              </CardHeader>
              <CardContent className="space-y-4">
                <p className="text-xs text-muted-foreground">
                  Panel URL / API token / webhook secret stay in <code>config.yml</code>.
                </p>
                <RuntimeFields
                  labels={RUNTIME_REMNAWAVE}
                  runtime={runtime}
                  runtimeValues={runtimeValues}
                  setRuntimeValues={setRuntimeValues}
                />
                <Button
                  onClick={() => saveRuntime(Object.keys(RUNTIME_REMNAWAVE))}
                  disabled={saving}
                >
                  Save Remnawave
                </Button>
              </CardContent>
            </Card>
          )}
        </TabsContent>

        {INTEGRATION_TABS.map((tab) => (
          <TabsContent key={tab.id} value={tab.id}>
            {!integrations || (!runtime && Object.keys(tab.runtime).length > 0) ? (
              <Spinner className="h-6 w-6" />
            ) : (
              <div className="space-y-4">
                {runtime && Object.keys(tab.runtime).length > 0 && (
                  <Card>
                    <CardHeader>
                      <CardTitle className="text-sm">{tab.label} settings</CardTitle>
                    </CardHeader>
                    <CardContent className="space-y-4">
                      <RuntimeFields
                        labels={tab.runtime}
                        runtime={runtime}
                        runtimeValues={runtimeValues}
                        setRuntimeValues={setRuntimeValues}
                      />
                      <Button
                        onClick={() => saveRuntime(Object.keys(tab.runtime))}
                        disabled={saving}
                      >
                        Save {tab.label} settings
                      </Button>
                    </CardContent>
                  </Card>
                )}
                <IntegrationCards
                  providers={integrations.filter((p) => tab.providers.includes(p.provider))}
                  forms={integrationForms}
                  setForms={setIntegrationForms}
                  saving={saving}
                  onSave={saveIntegration}
                />
                {tab.id === "email" && <SmtpTestCard saving={saving} />}
              </div>
            )}
          </TabsContent>
        ))}

        <TabsContent value="payments">
          {!payments ? (
            <Spinner className="h-6 w-6" />
          ) : (
            <IntegrationCards
              providers={payments}
              forms={providerForms}
              setForms={setProviderForms}
              saving={saving}
              onSave={saveProvider}
            />
          )}
        </TabsContent>

        <TabsContent value="flags">
          {flags === null ? (
            <Spinner className="h-6 w-6" />
          ) : (
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">Bot Feature Flags</CardTitle>
              </CardHeader>
              <CardContent>
                <div className="space-y-1.5">
                  <div className="flex items-center gap-2">
                    <Switch
                      checked={flags.legacy_bot_constructor}
                      onCheckedChange={(v: boolean) => handleToggle(v)}
                      disabled={saving}
                    />
                    <Label>Telegram Bot Menus</Label>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {flags.legacy_bot_constructor
                      ? "Purchases use the shared Tariff Constructor tree directly in chat."
                      : "The bot directs users to the MiniApp for purchases."}
                  </p>
                </div>
              </CardContent>
            </Card>
          )}
        </TabsContent>
      </Tabs>
    </div>
  );
}
