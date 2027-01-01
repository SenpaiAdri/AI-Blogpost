import { createClient } from '@supabase/supabase-js'
import type { Database } from './database.types'
import { retryingFetch } from './supabase-fetch'

const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL
const supabaseAnonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY

if (!supabaseUrl || !supabaseAnonKey) {
    throw new Error('Missing Supabase environment variables: NEXT_PUBLIC_SUPABASE_URL or NEXT_PUBLIC_SUPABASE_ANON_KEY')
}

// Standard client for public/user interactions (Respects RLS)
export const supabase = createClient<Database>(supabaseUrl, supabaseAnonKey, {
    global: { fetch: retryingFetch },
})
