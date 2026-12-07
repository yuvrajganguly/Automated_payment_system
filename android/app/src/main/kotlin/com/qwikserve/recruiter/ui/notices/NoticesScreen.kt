package com.qwikserve.recruiter.ui.notices

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Color as AColor
import android.graphics.pdf.PdfRenderer
import android.os.ParcelFileDescriptor
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Notifications
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import coil.compose.SubcomposeAsyncImage
import com.qwikserve.recruiter.BuildConfig
import com.qwikserve.recruiter.data.api.NoticeFeed
import com.qwikserve.recruiter.data.api.NoticeGap
import com.qwikserve.recruiter.data.api.PayoutApi
import com.qwikserve.recruiter.data.api.RateCard
import com.qwikserve.recruiter.ui.common.GhostAction
import com.qwikserve.recruiter.ui.common.Hairline
import com.qwikserve.recruiter.ui.common.Kicker
import com.qwikserve.recruiter.ui.common.Rule
import com.qwikserve.recruiter.ui.common.Segmented
import com.qwikserve.recruiter.ui.common.Tag
import com.qwikserve.recruiter.ui.common.rupees
import com.qwikserve.recruiter.ui.common.shortDate
import com.qwikserve.recruiter.ui.theme.Qwik
import dagger.hilt.android.lifecycle.HiltViewModel
import dagger.hilt.android.qualifiers.ApplicationContext
import java.io.File
import java.io.IOException
import javax.inject.Inject
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Notices: what the office wants the field to know.
 *
 * Two kinds for now. **Gaps** — "this company / store needs N riders" — posted
 * from the web console to the recruiters of one zone (or everyone), with a
 * fill count the server keeps by itself: each rider onboarded there since the
 * gap was posted brings it down. **Rate cards** — what each company (or one
 * store) pays, so a recruiter can answer "how much will I earn" on the spot.
 *
 * One ViewModel serves the bell in the header and this screen, so the badge
 * and the list cannot disagree. Opening the screen marks everything seen; the
 * items that were new keep their dot until you leave, so you can still tell
 * which ones they were.
 */
@HiltViewModel
class NoticesViewModel @Inject constructor(
    private val api: PayoutApi,
    @ApplicationContext private val context: Context,
) : ViewModel() {
    var feed by mutableStateOf<NoticeFeed?>(null)
        private set
    /** The bell's number. Zeroed as soon as the screen is opened, while the
     *  rows themselves keep their "new" marks for this visit. */
    var badge by mutableIntStateOf(0)
        private set
    var loading by mutableStateOf(false)
        private set
    var error by mutableStateOf<String?>(null)
        private set

    /** Set when the screen opens; honoured by whichever fetch lands next, so
     *  opening it while the startup fetch is still in flight is not lost. */
    private var wantSeen = false

    init { refresh() }

    fun refresh() {
        if (loading) return
        loading = true
        viewModelScope.launch {
            runCatching { api.noticeFeed() }
                .onSuccess {
                    feed = it
                    error = null
                    if (wantSeen) {
                        wantSeen = false
                        badge = 0
                        if (it.unread > 0) runCatching { api.noticesSeen() }
                    } else {
                        badge = it.unread
                    }
                }
                .onFailure {
                    error = if (it is IOException) {
                        "No signal — notices come from the server."
                    } else {
                        "Could not load notices right now."
                    }
                }
            loading = false
        }
    }

    /** Called when the Notices screen is opened. */
    fun opened() {
        wantSeen = true
        refresh()
    }

    /** A PDF card, drawn page by page. Coil can show the pictures; Android
     *  draws PDFs itself, so no viewer app or file sharing is needed. */
    suspend fun pdfPages(cardId: Long): List<Bitmap> = withContext(Dispatchers.IO) {
        val bytes = api.rateCardFile(cardId).use { it.bytes() }
        val file = File(context.cacheDir, "rate-card-$cardId.pdf")
        file.writeBytes(bytes)
        val out = mutableListOf<Bitmap>()
        ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY).use { fd ->
            PdfRenderer(fd).use { pdf ->
                for (i in 0 until minOf(pdf.pageCount, 8)) {
                    pdf.openPage(i).use { page ->
                        val scale = 1400f / page.width
                        val bmp = Bitmap.createBitmap(
                            1400,
                            (page.height * scale).toInt().coerceAtLeast(1),
                            Bitmap.Config.ARGB_8888,
                        )
                        bmp.eraseColor(AColor.WHITE)
                        page.render(bmp, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                        out += bmp
                    }
                }
            }
        }
        file.delete()
        out
    }
}

/** The bell in the header: a ring with the count of new notices on it. */
@Composable
fun NoticeBell(count: Int, selected: Boolean, onClick: () -> Unit) {
    Box(
        Modifier.size(40.dp).clip(CircleShape)
            .background(if (selected) Qwik.Ink else Qwik.Surface)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Icon(
            Icons.Outlined.Notifications,
            contentDescription = if (count > 0) "$count new notices" else "Notices",
            tint = if (selected) Qwik.Bg else Qwik.Ink,
            modifier = Modifier.size(22.dp),
        )
        if (count > 0) {
            Box(
                Modifier.align(Alignment.TopEnd)
                    .widthIn(min = 18.dp).height(18.dp)
                    .clip(CircleShape).background(Qwik.Accent)
                    .padding(horizontal = 4.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    if (count > 9) "9+" else count.toString(),
                    color = Qwik.Bg,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                )
            }
        }
    }
}

@Composable
fun NoticesScreen(
    vm: NoticesViewModel,
    onAddRider: (company: String, hub: String?) -> Unit,
) {
    LaunchedEffect(Unit) { vm.opened() }
    var part by rememberSaveable { mutableIntStateOf(0) }
    val f = vm.feed
    val openGaps = f?.gaps.orEmpty().count { it.state == "open" }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        Kicker("NOTICES", Modifier.padding(start = 20.dp, top = 16.dp, bottom = 10.dp))
        Segmented(
            listOf("Rider gaps", "Rate cards"),
            selected = part,
            onSelect = { part = it },
            modifier = Modifier.padding(horizontal = 20.dp).fillMaxWidth(),
            counts = listOf(openGaps, f?.rateCards?.size),
        )
        Spacer(Modifier.height(12.dp))
        Rule()

        vm.error?.let {
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(it, style = MaterialTheme.typography.bodyMedium, color = Qwik.Accent700, modifier = Modifier.weight(1f))
                GhostAction("Retry", onClick = { vm.refresh() })
            }
            Hairline()
        }

        if (part == 0) {
            val gaps = f?.gaps.orEmpty()
            Text(
                (f?.zone?.let { "Where ${it.replaceFirstChar { ch -> ch.uppercase() }} zone needs riders" } ?: "Where riders are needed") +
                    ". The count goes down by itself as riders are onboarded there.",
                style = MaterialTheme.typography.bodySmall,
                color = Qwik.N700,
                modifier = Modifier.padding(horizontal = 20.dp, vertical = 10.dp),
            )
            Hairline()
            if (gaps.isEmpty()) {
                Empty(if (vm.loading) "Loading…" else "No open gaps right now.")
            }
            gaps.forEach { g -> GapRow(g, onAddRider) }
        } else {
            val cards = f?.rateCards.orEmpty()
            if (cards.isEmpty()) {
                Empty(if (vm.loading) "Loading…" else "No rate cards posted yet.")
            }
            cards.forEach { c -> CardBlock(c, vm) }
        }
        Spacer(Modifier.height(24.dp))
    }
}

@Composable
private fun Empty(text: String) {
    Text(
        text,
        style = MaterialTheme.typography.bodyMedium,
        color = Qwik.N700,
        modifier = Modifier.padding(horizontal = 20.dp, vertical = 18.dp),
    )
}

@Composable
private fun NewDot(on: Boolean) {
    if (on) {
        Box(Modifier.size(8.dp).clip(CircleShape).background(Qwik.Accent))
        Spacer(Modifier.width(8.dp))
    }
}

/**
 * One gap. The big number is what is still needed — the thing a recruiter
 * acts on — with "filled of needed" and a bar under it.
 */
@Composable
private fun GapRow(g: NoticeGap, onAddRider: (String, String?) -> Unit) {
    val filled = g.state == "filled"
    Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 14.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            NewDot(g.unread && !filled)
            Column(Modifier.weight(1f)) {
                Text(g.company, style = MaterialTheme.typography.titleMedium, color = Qwik.Ink)
                Text(
                    listOfNotNull(g.hub ?: "Any store", if (g.zone == "All") "all zones" else "${g.zone} zone")
                        .joinToString(" · "),
                    style = MaterialTheme.typography.bodySmall,
                    color = Qwik.N700,
                )
            }
            Column(horizontalAlignment = Alignment.End) {
                Text(
                    if (filled) "✓" else g.remaining.toString(),
                    style = MaterialTheme.typography.headlineSmall,
                    color = if (filled) Qwik.N600 else Qwik.Accent,
                )
                Text(if (filled) "filled" else "needed", style = MaterialTheme.typography.bodySmall, color = Qwik.N600)
            }
        }
        Spacer(Modifier.height(8.dp))
        val frac = if (g.ridersNeeded > 0) g.filled.toFloat() / g.ridersNeeded else 0f
        Box(Modifier.fillMaxWidth().height(4.dp).background(Qwik.N300)) {
            Box(Modifier.fillMaxWidth(frac.coerceIn(0f, 1f)).height(4.dp).background(if (filled) Qwik.N600 else Qwik.Ink))
        }
        Spacer(Modifier.height(6.dp))
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                "${g.filled} of ${g.ridersNeeded} joined" + (g.closesOn?.let { " · until ${shortDate(it)}" } ?: ""),
                style = MaterialTheme.typography.bodySmall,
                color = Qwik.N700,
                modifier = Modifier.weight(1f),
            )
            g.joiningBonus?.takeIf { it > 0 }?.let { Tag("${rupees(it)} joining bonus", accent = true) }
        }
        g.note?.takeIf { it.isNotBlank() }?.let {
            Spacer(Modifier.height(4.dp))
            Text(it, style = MaterialTheme.typography.bodyMedium, color = Qwik.Ink)
        }
        if (!filled) {
            Spacer(Modifier.height(4.dp))
            GhostAction("Add a rider here", onClick = { onAddRider(g.company, g.hub) })
        }
    }
    Hairline()
}

/** One rate card: the lines as a two-column list, notes under, and the
 *  company's own card behind "View card" when one is attached. */
@Composable
private fun CardBlock(c: RateCard, vm: NoticesViewModel) {
    var viewing by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 14.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            NewDot(c.unread)
            Text(
                c.company + (c.hub?.let { " · $it" } ?: ""),
                style = MaterialTheme.typography.titleMedium,
                color = Qwik.Ink,
                modifier = Modifier.weight(1f),
            )
            Text("from ${shortDate(c.effectiveFrom)}", style = MaterialTheme.typography.bodySmall, color = Qwik.N600)
        }
        Spacer(Modifier.height(8.dp))
        c.lines.forEach { l ->
            Row(Modifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.Top) {
                Column(Modifier.weight(1f)) {
                    Text(l.label, style = MaterialTheme.typography.bodyLarge, color = Qwik.Ink)
                    l.note?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Qwik.N700) }
                }
                Spacer(Modifier.width(12.dp))
                Column(horizontalAlignment = Alignment.End) {
                    l.amount?.let { Text(rupees(it), style = MaterialTheme.typography.titleMedium, color = Qwik.Ink) }
                    l.unit?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Qwik.N600) }
                }
            }
        }
        c.notes?.takeIf { it.isNotBlank() }?.let {
            Spacer(Modifier.height(6.dp))
            Text(it, style = MaterialTheme.typography.bodySmall, color = Qwik.N700)
        }
        if (c.hasFile) {
            Spacer(Modifier.height(4.dp))
            GhostAction("View the company's card", onClick = { viewing = true })
        }
    }
    Hairline()
    if (viewing) CardFileDialog(c, vm, onClose = { viewing = false })
}

@Composable
private fun CardFileDialog(c: RateCard, vm: NoticesViewModel, onClose: () -> Unit) {
    val isPdf = c.fileType == "application/pdf" || c.fileName?.endsWith(".pdf", ignoreCase = true) == true
    Dialog(onDismissRequest = onClose, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Column(Modifier.fillMaxWidth().padding(12.dp).background(Qwik.Bg).padding(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    c.company + (c.hub?.let { " · $it" } ?: ""),
                    style = MaterialTheme.typography.titleMedium,
                    color = Qwik.Ink,
                    modifier = Modifier.weight(1f),
                )
                GhostAction("Close", onClick = onClose)
            }
            Spacer(Modifier.height(8.dp))
            Box(Modifier.fillMaxWidth().heightIn(min = 160.dp, max = 640.dp), contentAlignment = Alignment.Center) {
                if (isPdf) {
                    var pages by remember { mutableStateOf<List<Bitmap>?>(null) }
                    var failed by remember { mutableStateOf<String?>(null) }
                    LaunchedEffect(c.id) {
                        runCatching { vm.pdfPages(c.id) }
                            .onSuccess { pages = it }
                            .onFailure { failed = it.message ?: "unknown error" }
                    }
                    when {
                        failed != null -> Text("Can't show this card here ($failed).", color = Qwik.N700)
                        pages == null -> Text("Loading…", color = Qwik.N700)
                        else -> Column(Modifier.verticalScroll(rememberScrollState())) {
                            pages!!.forEach { bmp ->
                                Image(
                                    bmp.asImageBitmap(),
                                    contentDescription = "Rate card page",
                                    contentScale = ContentScale.FillWidth,
                                    modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp),
                                )
                            }
                        }
                    }
                } else {
                    SubcomposeAsyncImage(
                        model = BuildConfig.API_BASE_URL + "notices/rate-cards/${c.id}/file",
                        contentDescription = "Rate card",
                        contentScale = ContentScale.Fit,
                        modifier = Modifier.fillMaxWidth(),
                        loading = { Text("Loading…", color = Qwik.N700) },
                        error = { st ->
                            Text(
                                "Can't show this card here (" +
                                    (st.result.throwable.message ?: "unknown error").take(120) + ").",
                                color = Qwik.N700,
                            )
                        },
                    )
                }
            }
        }
    }
}
