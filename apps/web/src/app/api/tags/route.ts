import { NextRequest, NextResponse } from "next/server";
import { getPaginatedTags } from "@/lib/posts";

export const revalidate = 600;

export async function GET(request: NextRequest) {
  const { searchParams } = new URL(request.url);
  const offset = Number.parseInt(searchParams.get("offset") || "0", 10);
  const limit = Number.parseInt(searchParams.get("limit") || "50", 10);

  const safeOffset = Number.isFinite(offset) ? Math.max(0, offset) : 0;
  const safeLimit = Number.isFinite(limit) ? Math.min(Math.max(1, limit), 50) : 50;

  try {
    const result = await getPaginatedTags(safeOffset, safeLimit);
    return NextResponse.json(result, {
      headers: {
        "Cache-Control": "public, s-maxage=600, stale-while-revalidate=300",
      },
    });
  } catch (error) {
    console.error("Error in GET /api/tags:", error);
    return NextResponse.json(
      { error: "Temporarily unable to load data." },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }
}