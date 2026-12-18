/** Patient records as the Receptionist screens use them (GET/PUT /patients, POST /patients/walk-in). */

export type Gender = 'Male' | 'Female' | 'Other'

export type Patient = {
  id: number
  name: string
  phone: string | null
  age: number | null
  gender: Gender | null
  cnic: string | null
  email: string | null
  is_walk_in: boolean
  has_sign_in: boolean
  profile_complete: boolean
}

/** Contact details as typed into a form (numbers stay strings until sent). */
export type ContactForm = { name: string; phone: string; age: string; gender: Gender | ''; cnic: string }

export const emptyContact: ContactForm = { name: '', phone: '', age: '', gender: '', cnic: '' }

export const toContactForm = (p: Patient): ContactForm => ({
  name: p.name,
  phone: formatPhone(p.phone),
  age: p.age === null ? '' : String(p.age),
  gender: p.gender ?? '',
  cnic: p.cnic ?? '',
})

/** The request body for POST /patients/walk-in and PUT /patients/{id}. */
export const contactBody = (form: ContactForm) => ({
  name: form.name,
  phone: form.phone,
  age: form.age === '' ? null : Number(form.age),
  gender: form.gender || null,
  cnic: form.cnic.trim() || null,
})

/** Pydantic's messages for a missing or non-numeric field are technical; say them plainly. */
export function contactMessage(key: keyof ContactForm, raw: string): string {
  if (key === 'gender') return 'Choose a gender.'
  if (key === 'age' && !raw.startsWith('Enter')) return 'Enter the age in years.'
  return raw
}

/** "0300 1234567" */
export const formatPhone = (phone: string | null) => (phone ? `${phone.slice(0, 4)} ${phone.slice(4)}` : '')
