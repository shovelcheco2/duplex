package io.github.shovelcheco2.duplex

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontVariation
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

object Console {
    val ground = Color(0xFF0D1117)
    val panel = Color(0xFF151A22)
    val raised = Color(0xFF1B212B)
    val seam = Color(0xFF262C36)
    val text = Color(0xFFE6EDF3)
    val muted = Color(0xFF8B949E)
    val ok = Color(0xFF56D364)
    val wait = Color(0xFFE3B341)
    val move = Color(0xFF79C0FF)
    val bad = Color(0xFFF85149)
    val primary = Color(0xFF1F6FEB)
    val primaryEdge = Color(0xFF388BFD)
    val panelShape = RoundedCornerShape(8.dp)
    val controlShape = RoundedCornerShape(6.dp)
}

@OptIn(androidx.compose.ui.text.ExperimentalTextApi::class)
private fun variable(res: Int, weight: Int) =
    Font(res, FontWeight(weight), variationSettings = FontVariation.Settings(FontVariation.weight(weight)))

val Lexend = FontFamily(variable(R.font.lexend, 400), variable(R.font.lexend, 500), variable(R.font.lexend, 600))
val Mono = FontFamily(variable(R.font.jetbrains_mono, 400), variable(R.font.jetbrains_mono, 500))

private val colors = darkColorScheme(
    primary = Console.primary,
    onPrimary = Color.White,
    secondary = Console.move,
    onSecondary = Console.ground,
    background = Console.ground,
    onBackground = Console.text,
    surface = Console.ground,
    onSurface = Console.text,
    surfaceVariant = Console.raised,
    onSurfaceVariant = Console.muted,
    surfaceContainer = Console.panel,
    surfaceContainerHigh = Console.raised,
    surfaceContainerHighest = Console.raised,
    surfaceContainerLow = Console.panel,
    outline = Console.seam,
    outlineVariant = Console.seam,
    error = Console.bad,
    inverseSurface = Console.text,
    inverseOnSurface = Console.ground,
)

private val base = Typography()
private val typography = Typography(
    headlineSmall = TextStyle(fontFamily = Lexend, fontWeight = FontWeight(600), fontSize = 26.sp, lineHeight = 32.sp, letterSpacing = (-0.2).sp),
    titleLarge = TextStyle(fontFamily = Lexend, fontWeight = FontWeight(600), fontSize = 20.sp, lineHeight = 26.sp),
    titleMedium = base.titleMedium.copy(fontWeight = FontWeight.Medium),
    bodyLarge = base.bodyLarge,
    bodyMedium = base.bodyMedium,
    bodySmall = base.bodySmall,
    labelLarge = base.labelLarge.copy(fontWeight = FontWeight.Medium),
)

val monoSmall = TextStyle(fontFamily = Mono, fontSize = 12.sp, lineHeight = 16.sp, fontFeatureSettings = "tnum")
val panelTitle = TextStyle(fontFamily = Mono, fontSize = 11.sp, letterSpacing = 1.5.sp, color = Console.muted)

@Composable
fun DuplexTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = colors, typography = typography, content = content)
}

@Composable
fun Panel(title: String, modifier: Modifier = Modifier, trailing: String? = null, content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier.fillMaxWidth().background(Console.panel, Console.panelShape),
    ) {
        androidx.compose.foundation.layout.Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 12.dp)) {
            Text(title.uppercase(), style = panelTitle, maxLines = 1)
            Text(
                trailing.orEmpty(), style = panelTitle, maxLines = 1, overflow = TextOverflow.Ellipsis,
                textAlign = TextAlign.End, modifier = Modifier.weight(1f).padding(start = 12.dp),
            )
        }
        Seam()
        content()
    }
}

@Composable
fun Seam(modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().height(1.dp).background(Console.seam))
}

val consoleBorder = BorderStroke(1.dp, Console.seam)

@Composable
fun consoleButtonColors() = ButtonDefaults.outlinedButtonColors(containerColor = Console.raised, contentColor = Console.text)
