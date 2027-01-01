export type PostSlugRow = { id: string; slug: string };

export type FetchPostSlugPage = (params: {
    afterId: string | null;
    pageSize: number;
}) => Promise<{ data: PostSlugRow[] | null; error: { message: string } | null }>;

export async function paginatePostSlugs(
    fetchPage: FetchPostSlugPage,
    pageSize = 1000
): Promise<{ slug: string }[]> {
    if (!Number.isInteger(pageSize) || pageSize <= 0) {
        throw new Error(`Invalid pageSize: expected a positive integer, got ${pageSize}`);
    }

    const slugs: { slug: string }[] = [];
    let afterId: string | null = null;

    while (true) {
        const { data, error } = await fetchPage({ afterId, pageSize });

        if (error) {
            console.error("Error fetching post slugs:", error);
            throw new Error(`Failed to fetch post slugs: ${error.message}`);
        }

        const rows = data || [];
        if (rows.length === 0) {
            break;
        }

        for (const { slug } of rows) {
            slugs.push({ slug });
        }

        const nextAfterId = rows[rows.length - 1].id;
        if (nextAfterId === afterId) {
            throw new Error(`Pagination cursor did not advance past id ${afterId}`);
        }

        afterId = nextAfterId;
    }

    return slugs;
}
