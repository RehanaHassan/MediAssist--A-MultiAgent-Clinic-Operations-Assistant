import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ExternalLink, FileText, Loader2, Trash2, Upload } from 'lucide-react'

import { FormError } from '@/components/AuthLayout'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { apiFetch, api, errorCode, errorMessage } from '@/lib/api'
import { formatLongDate } from '@/lib/clinic'

/** GET /reference-documents entry. */
type ReferenceDocument = {
  id: number
  title: string
  source_url: string
  source_date: string | null
  file_type: string
  chunks: number
  created_at: string
}

type UploadForm = { title: string; source_url: string; source_date: string }

const ACCEPT = '.pdf,.md,.markdown,.txt'
const MAX_BYTES = 5 * 1024 * 1024

/** Which form field a refusal code belongs to. */
const FIELD_OF: Record<string, keyof UploadForm | 'file'> = {
  title_required: 'title',
  title_too_long: 'title',
  source_url_required: 'source_url',
  source_url_too_long: 'source_url',
  source_url_invalid: 'source_url',
  unsupported_file_type: 'file',
  unreadable_file: 'file',
  no_text: 'file',
  file_too_large: 'file',
}

/** Story 59: the Admin uploads and removes the Reference Documents that information answers
 * are drawn from. Uploading indexes the document; removing it takes all its passages out. */
export function ReferenceDocumentsPage() {
  const [documents, setDocuments] = useState<ReferenceDocument[] | null>(null)
  const [version, setVersion] = useState(0)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [removing, setRemoving] = useState<ReferenceDocument | null>(null)
  const [removeBusy, setRemoveBusy] = useState(false)
  const [removeError, setRemoveError] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    api.get<ReferenceDocument[]>('/reference-documents').then(
      (list) => current && setDocuments(list),
      () => current && setLoadError('Could not load the Reference Documents. Refresh the page to try again.'),
    )
    return () => {
      current = false
    }
  }, [version])

  const remove = async () => {
    if (!removing) return
    setRemoveBusy(true)
    setRemoveError(null)
    try {
      await api.delete(`/reference-documents/${removing.id}`)
      setNotice(`"${removing.title}" is removed. Answers no longer draw on it.`)
      setRemoving(null)
      setVersion((v) => v + 1)
    } catch (err) {
      setRemoveError(errorMessage(err) ?? 'Could not remove the document. Try again.')
    } finally {
      setRemoveBusy(false)
    }
  }

  return (
    <section className="space-y-6">
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Reference documents</h1>
        <p className="text-muted-foreground">
          The trusted documents MediAssist answers information questions from, and cites. Visit notes are never added here.
        </p>
      </div>

      {notice && (
        <p role="status" className="rounded-md border border-primary/30 bg-primary/10 px-3 py-2 text-sm text-primary">
          {notice}
        </p>
      )}
      <FormError message={loadError} />

      <UploadDocumentForm
        onStart={() => setNotice(null)}
        onUploaded={(document) => {
          setNotice(
            `"${document.title}" is uploaded and searchable (${document.chunks} passage${document.chunks === 1 ? '' : 's'}).`,
          )
          setVersion((v) => v + 1)
        }}
      />

      <div className="space-y-3">
        <h2 className="font-semibold">Documents{documents ? ` (${documents.length})` : ''}</h2>
        {!documents && !loadError && (
          <p className="text-sm text-muted-foreground">
            <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
          </p>
        )}
        {documents?.length === 0 && (
          <p className="text-sm text-muted-foreground">No Reference Documents yet. Upload one above.</p>
        )}
        {documents && documents.length > 0 && (
          <ul className="divide-y rounded-lg border bg-card">
            {documents.map((doc) => (
              <li key={doc.id} className="flex items-center gap-3 p-4">
                <FileText className="size-5 shrink-0 text-muted-foreground" aria-hidden />
                <div className="min-w-0 flex-1">
                  <p className="font-medium">{doc.title}</p>
                  <p className="text-sm text-muted-foreground">
                    <a
                      href={doc.source_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex max-w-full items-center gap-1 break-all underline-offset-2 hover:underline"
                    >
                      {doc.source_url}
                      <ExternalLink className="size-3 shrink-0" aria-hidden />
                    </a>
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {doc.source_date ? `Source date ${formatLongDate(doc.source_date)}` : 'No source date'} ·{' '}
                    {doc.file_type.toUpperCase()} · {doc.chunks} passage{doc.chunks === 1 ? '' : 's'}
                  </p>
                </div>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Remove ${doc.title}`}
                  onClick={() => (setNotice(null), setRemoveError(null), setRemoving(doc))}
                >
                  <Trash2 />
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <ConfirmDialog
        open={removing !== null}
        title="Remove this document?"
        confirmLabel="Remove document"
        cancelLabel="Keep it"
        destructive
        busy={removeBusy}
        onConfirm={() => void remove()}
        onCancel={() => setRemoving(null)}
      >
        <p>{removing?.title}</p>
        <p>All its passages leave the search index, so answers stop citing it. You can upload it again later.</p>
        <FormError message={removeError} />
      </ConfirmDialog>
    </section>
  )
}

function UploadDocumentForm({
  onUploaded,
  onStart,
}: {
  onUploaded: (document: ReferenceDocument) => void
  onStart: () => void
}) {
  const empty: UploadForm = { title: '', source_url: '', source_date: '' }
  const [form, setForm] = useState<UploadForm>(empty)
  const [file, setFile] = useState<File | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const set = (key: keyof UploadForm) => (event: { target: { value: string } }) =>
    setForm((f) => ({ ...f, [key]: event.target.value }))

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    onStart()
    setErrors({})
    setError(null)
    const missing: Record<string, string> = {}
    if (!form.title.trim()) missing.title = 'Enter the title.'
    if (!form.source_url.trim()) missing.source_url = 'Enter where the document comes from.'
    else if (!/^https?:\/\//.test(form.source_url.trim())) missing.source_url = 'Start with http:// or https://.'
    if (!file) missing.file = 'Choose a PDF, Markdown or text file.'
    else if (file.size > MAX_BYTES) missing.file = 'The file is larger than 5 MB.'
    if (Object.keys(missing).length) return setErrors(missing)

    const data = new FormData()
    data.append('file', file!)
    data.append('title', form.title.trim())
    data.append('source_url', form.source_url.trim())
    if (form.source_date) data.append('source_date', form.source_date)
    setBusy(true)
    try {
      const document = await apiFetch<ReferenceDocument>('/reference-documents', { method: 'POST', body: data })
      onUploaded(document)
      setForm(empty)
      setFile(null)
      if (fileInput.current) fileInput.current.value = ''
    } catch (err) {
      const message = errorMessage(err) ?? 'Could not upload the document. Try again.'
      const field = FIELD_OF[errorCode(err) ?? '']
      if (field) setErrors({ [field]: message })
      else setError(message)
    } finally {
      setBusy(false)
    }
  }

  const invalid = (key: string) => ({ 'aria-invalid': Boolean(errors[key]) || undefined })
  const message = (key: string) => errors[key] && <p className="text-sm text-destructive">{errors[key]}</p>

  return (
    <form className="space-y-4 rounded-lg border bg-card p-4 sm:p-6" onSubmit={submit} noValidate>
      <h2 className="font-semibold">Upload a document</h2>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label htmlFor="doc-title">Title</Label>
          <Input id="doc-title" maxLength={200} placeholder="Paracetamol leaflet" value={form.title} onChange={set('title')} {...invalid('title')} />
          {message('title')}
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="doc-source">Source URL</Label>
          <Input
            id="doc-source"
            type="url"
            maxLength={500}
            placeholder="https://www.nhs.uk/medicines/paracetamol-for-adults/"
            value={form.source_url}
            onChange={set('source_url')}
            {...invalid('source_url')}
          />
          {message('source_url')}
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="doc-date">Source date (optional)</Label>
          <Input id="doc-date" type="date" value={form.source_date} onChange={set('source_date')} />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="doc-file">File (PDF, Markdown or text, up to 5 MB)</Label>
          <Input
            id="doc-file"
            ref={fileInput}
            type="file"
            accept={ACCEPT}
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            className="file:mr-3 file:border-0 file:bg-transparent file:text-sm file:font-medium"
            {...invalid('file')}
          />
          {message('file')}
        </div>
      </div>
      <FormError message={error} />
      <Button type="submit" disabled={busy}>
        {busy ? <Loader2 className="animate-spin" /> : <Upload />}
        {busy ? 'Uploading and indexing…' : 'Upload and index'}
      </Button>
    </form>
  )
}
