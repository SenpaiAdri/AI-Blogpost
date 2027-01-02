export type Json =
  | string
  | number
  | boolean
  | null
  | { [key: string]: Json | undefined }
  | Json[]

export type Database = {
  // Allows to automatically instantiate createClient with right options
  // instead of createClient<Database, { PostgrestVersion: 'XX' }>(URL, KEY)
  __InternalSupabase: {
    PostgrestVersion: "14.18"
  }
  public: {
    Tables: {
      ai_generation_logs: {
        Row: {
          cost_usd: number | null
          created_at: string
          failure_reason: string | null
          id: string
          input_tokens: number | null
          output_json: Json | null
          output_tokens: number | null
          run_id: string | null
          selected_model: string | null
          source_name: string
          source_url: string
          stage: string | null
          status: string
          topic: string
          validated: boolean
        }
        ComputedFields: never
        Insert: {
          cost_usd?: number | null
          created_at?: string
          failure_reason?: string | null
          id?: string
          input_tokens?: number | null
          output_json?: Json | null
          output_tokens?: number | null
          run_id?: string | null
          selected_model?: string | null
          source_name: string
          source_url: string
          stage?: string | null
          status: string
          topic: string
          validated?: boolean
        }
        Update: {
          cost_usd?: number | null
          created_at?: string
          failure_reason?: string | null
          id?: string
          input_tokens?: number | null
          output_json?: Json | null
          output_tokens?: number | null
          run_id?: string | null
          selected_model?: string | null
          source_name?: string
          source_url?: string
          stage?: string | null
          status?: string
          topic?: string
          validated?: boolean
        }
        Relationships: [
          {
            foreignKeyName: "ai_generation_logs_run_id_fkey"
            columns: ["run_id"]
            isOneToOne: false
            referencedRelation: "ingest_runs"
            referencedColumns: ["id"]
          },
        ]
      }
      comments: {
        Row: {
          ai_model: string | null
          author_name: string | null
          author_type: string
          author_user_id: string | null
          body: string
          created_at: string
          id: string
          moderated_at: string | null
          moderated_by: string | null
          parent_id: string | null
          post_id: string
          status: string
        }
        ComputedFields: never
        Insert: {
          ai_model?: string | null
          author_name?: string | null
          author_type: string
          author_user_id?: string | null
          body: string
          created_at?: string
          id?: string
          moderated_at?: string | null
          moderated_by?: string | null
          parent_id?: string | null
          post_id: string
          status?: string
        }
        Update: {
          ai_model?: string | null
          author_name?: string | null
          author_type?: string
          author_user_id?: string | null
          body?: string
          created_at?: string
          id?: string
          moderated_at?: string | null
          moderated_by?: string | null
          parent_id?: string | null
          post_id?: string
          status?: string
        }
        Relationships: [
          {
            foreignKeyName: "comments_parent_id_fkey"
            columns: ["parent_id"]
            isOneToOne: false
            referencedRelation: "comments"
            referencedColumns: ["id"]
          },
          {
            foreignKeyName: "comments_post_id_fkey"
            columns: ["post_id"]
            isOneToOne: false
            referencedRelation: "posts"
            referencedColumns: ["id"]
          },
        ]
      }
      ingest_items: {
        Row: {
          attempts: number
          canonical_url: string
          cluster_key: string | null
          created_at: string
          id: string
          last_error: string | null
          locked_at: string | null
          locked_by: string | null
          next_retry_at: string | null
          post_id: string | null
          published_at: string | null
          relevance_score: number | null
          score_reason: string | null
          scraped_content: string | null
          secondary_sources: NonNullable<Json>
          snippet: string | null
          source_name: string
          status: string
          title: string
          updated_at: string
          url: string
        }
        ComputedFields: never
        Insert: {
          attempts?: number
          canonical_url: string
          cluster_key?: string | null
          created_at?: string
          id?: string
          last_error?: string | null
          locked_at?: string | null
          locked_by?: string | null
          next_retry_at?: string | null
          post_id?: string | null
          published_at?: string | null
          relevance_score?: number | null
          score_reason?: string | null
          scraped_content?: string | null
          secondary_sources?: NonNullable<Json>
          snippet?: string | null
          source_name: string
          status?: string
          title: string
          updated_at?: string
          url: string
        }
        Update: {
          attempts?: number
          canonical_url?: string
          cluster_key?: string | null
          created_at?: string
          id?: string
          last_error?: string | null
          locked_at?: string | null
          locked_by?: string | null
          next_retry_at?: string | null
          post_id?: string | null
          published_at?: string | null
          relevance_score?: number | null
          score_reason?: string | null
          scraped_content?: string | null
          secondary_sources?: NonNullable<Json>
          snippet?: string | null
          source_name?: string
          status?: string
          title?: string
          updated_at?: string
          url?: string
        }
        Relationships: [
          {
            foreignKeyName: "ingest_items_post_id_fkey"
            columns: ["post_id"]
            isOneToOne: false
            referencedRelation: "posts"
            referencedColumns: ["id"]
          },
        ]
      }
      ingest_runs: {
        Row: {
          comments_created_count: number
          config_snapshot: Json
          created_at: string
          discovered_count: number
          error_count: number
          finished_at: string | null
          id: string
          note: string | null
          openrouter_credits_usd: number | null
          pipeline: string
          posts_drafted_count: number
          posts_published_count: number
          processed_count: number
          skipped_count: number
          stage: string | null
          started_at: string
          status: string
          total_cost_usd: number
          total_input_tokens: number
          total_output_tokens: number
          trigger_source: string
        }
        ComputedFields: never
        Insert: {
          comments_created_count?: number
          config_snapshot?: Json
          created_at?: string
          discovered_count?: number
          error_count?: number
          finished_at?: string | null
          id?: string
          note?: string | null
          openrouter_credits_usd?: number | null
          pipeline: string
          posts_drafted_count?: number
          posts_published_count?: number
          processed_count?: number
          skipped_count?: number
          stage?: string | null
          started_at?: string
          status?: string
          total_cost_usd?: number
          total_input_tokens?: number
          total_output_tokens?: number
          trigger_source?: string
        }
        Update: {
          comments_created_count?: number
          config_snapshot?: Json
          created_at?: string
          discovered_count?: number
          error_count?: number
          finished_at?: string | null
          id?: string
          note?: string | null
          openrouter_credits_usd?: number | null
          pipeline?: string
          posts_drafted_count?: number
          posts_published_count?: number
          processed_count?: number
          skipped_count?: number
          stage?: string | null
          started_at?: string
          status?: string
          total_cost_usd?: number
          total_input_tokens?: number
          total_output_tokens?: number
          trigger_source?: string
        }
        Relationships: []
      }
      pipeline_dispatch_events: {
        Row: {
          created_at: string
          id: string
          note: string | null
          pipeline: string
          ref: string
          status: string
          triggered_by: string
          workflow_file: string
        }
        ComputedFields: never
        Insert: {
          created_at?: string
          id?: string
          note?: string | null
          pipeline: string
          ref?: string
          status: string
          triggered_by: string
          workflow_file: string
        }
        Update: {
          created_at?: string
          id?: string
          note?: string | null
          pipeline?: string
          ref?: string
          status?: string
          triggered_by?: string
          workflow_file?: string
        }
        Relationships: []
      }
      post_moderation_events: {
        Row: {
          action: string
          created_at: string
          created_by: string
          id: string
          new_is_published: boolean
          post_id: string
          previous_is_published: boolean
          reason: string | null
        }
        ComputedFields: never
        Insert: {
          action: string
          created_at?: string
          created_by: string
          id?: string
          new_is_published: boolean
          post_id: string
          previous_is_published: boolean
          reason?: string | null
        }
        Update: {
          action?: string
          created_at?: string
          created_by?: string
          id?: string
          new_is_published?: boolean
          post_id?: string
          previous_is_published?: boolean
          reason?: string | null
        }
        Relationships: [
          {
            foreignKeyName: "post_moderation_events_post_id_fkey"
            columns: ["post_id"]
            isOneToOne: false
            referencedRelation: "posts"
            referencedColumns: ["id"]
          },
        ]
      }
      post_tags: {
        Row: {
          post_id: string
          tag_id: number
        }
        ComputedFields: never
        Insert: {
          post_id: string
          tag_id: number
        }
        Update: {
          post_id?: string
          tag_id?: number
        }
        Relationships: [
          {
            foreignKeyName: "post_tags_post_id_fkey"
            columns: ["post_id"]
            isOneToOne: false
            referencedRelation: "posts"
            referencedColumns: ["id"]
          },
          {
            foreignKeyName: "post_tags_tag_id_fkey"
            columns: ["tag_id"]
            isOneToOne: false
            referencedRelation: "tags"
            referencedColumns: ["id"]
          },
        ]
      }
      posts: {
        Row: {
          ai_model: string | null
          content: string | null
          cover_image: string | null
          created_at: string
          created_by: string | null
          excerpt: string | null
          id: string
          ingest_item_id: string | null
          is_published: boolean | null
          origin: string
          published_at: string | null
          search_vector: unknown
          slug: string
          source_url: Json | null
          title: string
          tldr: Json | null
          updated_at: string
        }
        ComputedFields: never
        Insert: {
          ai_model?: string | null
          content?: string | null
          cover_image?: string | null
          created_at?: string
          created_by?: string | null
          excerpt?: string | null
          id?: string
          ingest_item_id?: string | null
          is_published?: boolean | null
          origin?: string
          published_at?: string | null
          search_vector?: unknown
          slug: string
          source_url?: Json | null
          title: string
          tldr?: Json | null
          updated_at?: string
        }
        Update: {
          ai_model?: string | null
          content?: string | null
          cover_image?: string | null
          created_at?: string
          created_by?: string | null
          excerpt?: string | null
          id?: string
          ingest_item_id?: string | null
          is_published?: boolean | null
          origin?: string
          published_at?: string | null
          search_vector?: unknown
          slug?: string
          source_url?: Json | null
          title?: string
          tldr?: Json | null
          updated_at?: string
        }
        Relationships: [
          {
            foreignKeyName: "posts_ingest_item_id_fkey"
            columns: ["ingest_item_id"]
            isOneToOne: true
            referencedRelation: "ingest_items"
            referencedColumns: ["id"]
          },
        ]
      }
      rss_sources: {
        Row: {
          created_at: string
          error_count: number | null
          id: string
          is_active: boolean
          last_fetched_at: string | null
          name: string
          url: string
        }
        ComputedFields: never
        Insert: {
          created_at?: string
          error_count?: number | null
          id?: string
          is_active?: boolean
          last_fetched_at?: string | null
          name: string
          url: string
        }
        Update: {
          created_at?: string
          error_count?: number | null
          id?: string
          is_active?: boolean
          last_fetched_at?: string | null
          name?: string
          url?: string
        }
        Relationships: []
      }
      tags: {
        Row: {
          id: number
          name: string
          slug: string
        }
        ComputedFields: never
        Insert: {
          id?: number
          name: string
          slug: string
        }
        Update: {
          id?: number
          name?: string
          slug?: string
        }
        Relationships: []
      }
      topic_guidance: {
        Row: {
          created_at: string
          created_by: string
          deactivated_at: string | null
          deactivated_by: string | null
          expires_at: string
          id: string
          keyword: string
          normalized_keyword: string
          status: string
          weight: number
        }
        ComputedFields: never
        Insert: {
          created_at?: string
          created_by: string
          deactivated_at?: string | null
          deactivated_by?: string | null
          expires_at: string
          id?: string
          keyword: string
          normalized_keyword: string
          status?: string
          weight?: number
        }
        Update: {
          created_at?: string
          created_by?: string
          deactivated_at?: string | null
          deactivated_by?: string | null
          expires_at?: string
          id?: string
          keyword?: string
          normalized_keyword?: string
          status?: string
          weight?: number
        }
        Relationships: []
      }
    }
    Views: {
      [_ in never]: never
    }
    Functions: {
      claim_ingest_items: {
        Args: {
          p_batch_size?: number
          p_lease_seconds?: number
          p_max_attempts?: number
          p_worker_id: string
        }
        Returns: {
          attempts: number
          canonical_url: string
          cluster_key: string | null
          created_at: string
          id: string
          last_error: string | null
          locked_at: string | null
          locked_by: string | null
          next_retry_at: string | null
          post_id: string | null
          published_at: string | null
          relevance_score: number | null
          score_reason: string | null
          scraped_content: string | null
          secondary_sources: NonNullable<Json>
          snippet: string | null
          source_name: string
          status: string
          title: string
          updated_at: string
          url: string
        }[]
        SetofOptions: {
          from: "*"
          to: "ingest_items"
          isOneToOne: false
          isSetofReturn: true
        }
      }
    }
    Enums: {
      [_ in never]: never
    }
    CompositeTypes: {
      [_ in never]: never
    }
  }
}

type DatabaseWithoutInternals = Omit<Database, "__InternalSupabase">

type DefaultSchema = DatabaseWithoutInternals[Extract<keyof Database, "public">]

export type Tables<
  DefaultSchemaTableNameOrOptions extends
    | keyof (DefaultSchema["Tables"] & DefaultSchema["Views"])
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends (DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof (DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"] &
        DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Views"])
    : never) = never,
> = DefaultSchemaTableNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals
}
  ? (DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"] &
      DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Views"])[TableName] extends {
      Row: infer R
    }
    ? R
    : never
  : DefaultSchemaTableNameOrOptions extends keyof (DefaultSchema["Tables"] &
        DefaultSchema["Views"])
    ? (DefaultSchema["Tables"] &
        DefaultSchema["Views"])[DefaultSchemaTableNameOrOptions] extends {
        Row: infer R
      }
      ? R
      : never
    : never

export type TablesInsert<
  DefaultSchemaTableNameOrOptions extends
    | keyof DefaultSchema["Tables"]
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends (DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"]
    : never) = never,
> = DefaultSchemaTableNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals
}
  ? DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"][TableName] extends {
      Insert: infer I
    }
    ? I
    : never
  : DefaultSchemaTableNameOrOptions extends keyof DefaultSchema["Tables"]
    ? DefaultSchema["Tables"][DefaultSchemaTableNameOrOptions] extends {
        Insert: infer I
      }
      ? I
      : never
    : never

export type TablesUpdate<
  DefaultSchemaTableNameOrOptions extends
    | keyof DefaultSchema["Tables"]
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends (DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"]
    : never) = never,
> = DefaultSchemaTableNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals
}
  ? DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"][TableName] extends {
      Update: infer U
    }
    ? U
    : never
  : DefaultSchemaTableNameOrOptions extends keyof DefaultSchema["Tables"]
    ? DefaultSchema["Tables"][DefaultSchemaTableNameOrOptions] extends {
        Update: infer U
      }
      ? U
      : never
    : never

export type Enums<
  DefaultSchemaEnumNameOrOptions extends
    | keyof DefaultSchema["Enums"]
    | { schema: keyof DatabaseWithoutInternals },
  EnumName extends (DefaultSchemaEnumNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaEnumNameOrOptions["schema"]]["Enums"]
    : never) = never,
> = DefaultSchemaEnumNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals
}
  ? DatabaseWithoutInternals[DefaultSchemaEnumNameOrOptions["schema"]]["Enums"][EnumName]
  : DefaultSchemaEnumNameOrOptions extends keyof DefaultSchema["Enums"]
    ? DefaultSchema["Enums"][DefaultSchemaEnumNameOrOptions]
    : never

export type CompositeTypes<
  PublicCompositeTypeNameOrOptions extends
    | keyof DefaultSchema["CompositeTypes"]
    | { schema: keyof DatabaseWithoutInternals },
  CompositeTypeName extends (PublicCompositeTypeNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[PublicCompositeTypeNameOrOptions["schema"]]["CompositeTypes"]
    : never) = never,
> = PublicCompositeTypeNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals
}
  ? DatabaseWithoutInternals[PublicCompositeTypeNameOrOptions["schema"]]["CompositeTypes"][CompositeTypeName]
  : PublicCompositeTypeNameOrOptions extends keyof DefaultSchema["CompositeTypes"]
    ? DefaultSchema["CompositeTypes"][PublicCompositeTypeNameOrOptions]
    : never

export const Constants = {
  public: {
    Enums: {},
  },
} as const
