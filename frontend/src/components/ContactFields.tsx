import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select } from '@/components/ui/select'
import { contactMessage, type ContactForm } from '@/lib/patients'

type Props = {
  form: ContactForm
  errors: Record<string, string>
  onChange: (form: ContactForm) => void
  /** Keeps ids unique when two forms are on screen. */
  idPrefix: string
}

/** Name, mobile, age, gender and an optional CNIC. No email: Walk-ins have none, and
 * an app Patient's email comes from their sign-in. */
export function ContactFields({ form, errors, onChange, idPrefix }: Props) {
  const id = (key: keyof ContactForm) => `${idPrefix}-${key}`
  const set = (key: keyof ContactForm) => (event: { target: { value: string } }) =>
    onChange({ ...form, [key]: event.target.value })
  const invalid = (key: keyof ContactForm) => ({ 'aria-invalid': Boolean(errors[key]) || undefined })
  const message = (key: keyof ContactForm) =>
    errors[key] && <p className="text-sm text-destructive">{contactMessage(key, errors[key])}</p>

  return (
    <div className="space-y-3">
      <div className="space-y-1.5">
        <Label htmlFor={id('name')}>Full name</Label>
        <Input id={id('name')} autoComplete="off" value={form.name} onChange={set('name')} {...invalid('name')} />
        {message('name')}
      </div>
      <div className="space-y-1.5">
        <Label htmlFor={id('phone')}>Mobile number</Label>
        <Input
          id={id('phone')}
          type="tel"
          inputMode="tel"
          autoComplete="off"
          placeholder="0300 1234567"
          value={form.phone}
          onChange={set('phone')}
          {...invalid('phone')}
        />
        {message('phone')}
      </div>
      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1.5">
          <Label htmlFor={id('age')}>Age</Label>
          <Input
            id={id('age')}
            type="number"
            inputMode="numeric"
            min={0}
            max={120}
            value={form.age}
            onChange={set('age')}
            {...invalid('age')}
          />
          {message('age')}
        </div>
        <div className="space-y-1.5">
          <Label htmlFor={id('gender')}>Gender</Label>
          <Select id={id('gender')} value={form.gender} onChange={set('gender')} {...invalid('gender')}>
            <option value="" disabled>
              Choose…
            </option>
            <option>Female</option>
            <option>Male</option>
            <option>Other</option>
          </Select>
          {message('gender')}
        </div>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor={id('cnic')}>
          CNIC <span className="font-normal text-muted-foreground">(optional)</span>
        </Label>
        <Input
          id={id('cnic')}
          inputMode="numeric"
          autoComplete="off"
          placeholder="42101-1234567-1"
          value={form.cnic}
          onChange={set('cnic')}
          {...invalid('cnic')}
        />
        {message('cnic')}
      </div>
    </div>
  )
}
